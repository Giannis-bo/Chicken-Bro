import argparse
import logging
import os
import re
import time
from collections.abc import Callable
from threading import Event, Thread

from server.app.platform.config import AppSettings
from server.app.platform.postgres import PostgresConnectionFactory
from server.app.platform.worker_heartbeat import WorkerHeartbeatWriter
from server.app.worker.handlers import HandlerRegistry, RetryableJobError, UnknownJobHandler
from server.app.worker.leases import JobLease, LostLeaseError, PostgresJobQueue
from server.app.worker.monitor import WorkerLaneMonitor


LOGGER = logging.getLogger(__name__)
_WORKER_ID = re.compile(r"[a-zA-Z0-9._:-]{1,64}\Z")


class Worker:
    def __init__(
        self,
        *,
        queue: PostgresJobQueue,
        handlers: HandlerRegistry,
        worker_id: str,
        lease_seconds: int = 30,
        poll_seconds: float = 1.0,
        heartbeat_interval_seconds: float | None = None,
        service_heartbeat: Callable[[], None] | None = None,
        monitor: WorkerLaneMonitor | None = None,
        reconcile: Callable[[], int] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if _WORKER_ID.fullmatch(worker_id) is None:
            raise ValueError("worker_id must match [a-zA-Z0-9._:-]{1,64}")
        if not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 1 and 3600")
        if not 0.1 <= poll_seconds <= 30:
            raise ValueError("poll_seconds must be between 0.1 and 30")
        heartbeat_interval = (
            min(10.0, max(0.1, lease_seconds / 3))
            if heartbeat_interval_seconds is None
            else float(heartbeat_interval_seconds)
        )
        if heartbeat_interval <= 0 or heartbeat_interval >= lease_seconds:
            raise ValueError("heartbeat interval must be positive and shorter than the lease")
        self.queue = queue
        self.handlers = handlers
        self.worker_id = worker_id
        self.lease_seconds = lease_seconds
        self.poll_seconds = poll_seconds
        self.heartbeat_interval_seconds = heartbeat_interval
        self.service_heartbeat = service_heartbeat or (lambda: None)
        self.monitor = monitor
        self.reconcile = reconcile
        self.next_reconcile = 0.0
        self.sleep = sleep

    def run_once(self) -> bool:
        if self.reconcile and time.monotonic() >= self.next_reconcile:
            self.next_reconcile = time.monotonic() + 60
            try:
                repaired = self.reconcile()
                if repaired:
                    LOGGER.warning("reconciled_failed_simc_jobs count=%d", repaired)
            except Exception as error:
                LOGGER.error("simc_reconciliation_failed exception_type=%s", type(error).__name__)
        lease = self.queue.claim(worker_id=self.worker_id, lease_seconds=self.lease_seconds)
        if self.monitor:
            self.monitor.polled("simc")
        self.service_heartbeat()
        if lease is None:
            return False
        try:
            handler = self.handlers.resolve(lease.domain, lease.command_type)
        except UnknownJobHandler:
            self._fail_lease(lease, error_code="UNKNOWN_JOB_HANDLER", retryable=False)
            return True

        handler_error, heartbeat_error = self._run_handler_with_heartbeat(handler, lease)
        if handler_error is None and self.handlers.settles_lease(lease.domain, lease.command_type):
            # A heartbeat racing the successful transaction can already see a closed claim.
            return True
        if heartbeat_error is not None:
            LOGGER.warning(
                "v2 worker lost or could not renew its lease",
                extra={
                    "jobId": str(lease.id),
                    "workerId": self.worker_id,
                    "exceptionClass": heartbeat_error.__class__.__name__,
                },
            )
            return True

        if handler_error is None:
            try:
                self.queue.succeed(lease.id, worker_id=self.worker_id, attempt=lease.attempt)
            except LostLeaseError:
                pass
        elif isinstance(handler_error, RetryableJobError):
            self._fail_lease(lease, error_code=handler_error.code, retryable=True)
        elif isinstance(handler_error, Exception):
            LOGGER.warning(
                "v2 worker handler failed",
                extra={
                    "jobId": str(lease.id),
                    "workerId": self.worker_id,
                    "exceptionClass": handler_error.__class__.__name__,
                },
            )
            self._fail_lease(lease, error_code="JOB_HANDLER_FAILED", retryable=False)
        else:
            raise handler_error
        return True

    def _run_handler_with_heartbeat(
        self,
        handler: Callable[[JobLease], object],
        lease: JobLease,
    ) -> tuple[BaseException | None, BaseException | None]:
        done = Event()
        handler_errors: list[BaseException] = []

        def run_handler() -> None:
            try:
                handler(lease)
            except BaseException as error:
                handler_errors.append(error)
            finally:
                done.set()

        thread = Thread(
            target=run_handler,
            name=f"job-{lease.id}",
            daemon=True,
        )
        thread.start()
        heartbeat_error: BaseException | None = None
        while not done.wait(self.heartbeat_interval_seconds):
            try:
                self.queue.heartbeat(
                    lease.id,
                    worker_id=self.worker_id,
                    attempt=lease.attempt,
                    lease_seconds=self.lease_seconds,
                )
                if self.monitor:
                    self.monitor.progress("simc")
                self.service_heartbeat()
            except BaseException as error:
                heartbeat_error = error
                break
        done.wait()
        thread.join()
        return (handler_errors[0] if handler_errors else None), heartbeat_error

    def _fail_lease(self, lease: JobLease, *, error_code: str, retryable: bool) -> None:
        try:
            self.queue.fail(
                lease.id,
                worker_id=self.worker_id,
                attempt=lease.attempt,
                error_code=error_code,
                retryable=retryable,
            )
        except LostLeaseError:
            pass

    def run_forever(self, stop_requested: Callable[[], bool]) -> None:
        while not stop_requested():
            if not self.run_once():
                self.sleep(self.poll_seconds)


def build_worker(*, worker_id: str, lease_seconds: int, settings: AppSettings | None = None,
                 monitor_lanes: bool = False) -> Worker:
    settings = settings or AppSettings.from_env(os.environ)
    if settings.worker_scope != "web":
        raise ValueError("Web consumers require Web worker scope")
    from server.app.simulation.compiler import SimcProfileCompiler
    from server.app.simulation.readiness import SimcReadinessValidator, SimcRuntimeCapabilities
    from server.app.simulation.repository import PostgresSimulationRepository
    from server.app.simulation.worker import LocalSimulationCraftPort, SimulationResultParser, SimulationWorker

    connection_factory = PostgresConnectionFactory(settings).connection
    repository = PostgresSimulationRepository(connection_factory)
    queue = PostgresJobQueue(connection_factory, on_terminal_failure=repository.close_failed_queue_jobs)
    runtime_capabilities = SimcRuntimeCapabilities.from_env()
    simulation_worker = SimulationWorker(
        repository=repository,
        simc=LocalSimulationCraftPort(runtime_revision=runtime_capabilities.runtime_revision),
        worker_id=worker_id,
        compiler=SimcProfileCompiler(capabilities=runtime_capabilities),
        readiness_validator=SimcReadinessValidator(),
        runtime_capabilities=runtime_capabilities,
        result_parser=SimulationResultParser(),
    )
    handlers = HandlerRegistry()
    handlers.register("simc", "run_simulation", simulation_worker.handle, settles_lease=True)
    heartbeat_writer = WorkerHeartbeatWriter(
        path=settings.worker_heartbeat_path,
        environment=settings.environment,
        worker_id=worker_id,
    )
    monitor = None
    if monitor_lanes:
        monitor = WorkerLaneMonitor(connection_factory, heartbeat_writer, durable=settings.chat_durable_enabled)
    return Worker(
        queue=queue,
        handlers=handlers,
        worker_id=worker_id,
        lease_seconds=lease_seconds,
        poll_seconds=settings.worker_poll_seconds,
        # A one-shot SimC command must not replace the managed web worker's multi-lane evidence.
        service_heartbeat=None,
        monitor=monitor,
        reconcile=repository.reconcile_failed_jobs,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the isolated v2 PostgreSQL worker")
    parser.add_argument("--once", action="store_true", help="claim at most one job and exit")
    parser.add_argument("--worker-id", default=os.environ.get("HOSTNAME", "worker-v2"))
    parser.add_argument("--lease-seconds", type=int, default=30)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = AppSettings.from_env(os.environ)
        if settings.worker_scope == "qq_official":
            from server.app.channels.qq_official.queue_health import monitor
            return monitor(settings, args.worker_id, once=args.once)
        worker = build_worker(worker_id=args.worker_id, lease_seconds=args.lease_seconds,
                              settings=settings, monitor_lanes=not args.once)
    except ValueError as error:
        build_parser().error(str(error))
    if args.once:
        worker.run_once()
        return 0
    stop=Event()
    connection_factory=PostgresConnectionFactory(settings).connection
    if settings.chat_durable_enabled:
        from server.app.chickenbro.worker import start_chat_workers
        start_chat_workers(settings, connection_factory, stop, monitor=worker.monitor)
    from server.app.poe2.worker import Poe2Worker
    from server.app.poe2.repository import PostgresPoe2Repository
    from server.app.poe2.engine import PobEngine
    poe2_worker=Poe2Worker(PostgresPoe2Repository(connection_factory),PobEngine(), monitor=worker.monitor)
    from server.app.poe2.imports.repository import PostgresImportRepository
    from server.app.poe2.imports.worker import ImportWorker
    from server.app.poe2.imports.sources.wegame import collect_wegame
    from server.app.poe2.imports.mapping import map as map_character_snapshot
    from server.app.poe2.character_bridge import convert_character
    import_worker=ImportWorker(PostgresImportRepository(connection_factory),PobEngine(),
        collect=collect_wegame,map=map_character_snapshot,convert=convert_character,monitor=worker.monitor)
    def import_lane():
        while not stop.is_set():
            try:
                if import_worker.run_once():continue
            except Exception as error:
                LOGGER.error('poe2_import_lane_error exception_type=%s',type(error).__name__)
            stop.wait(1)
    Thread(target=import_lane,daemon=True,name='poe2-import-worker').start()
    def poe2_lane():
        while not stop.is_set():
            try:
                if poe2_worker.run_once():continue
            except Exception as error:
                LOGGER.error('poe2_lane_error exception_type=%s',type(error).__name__)
            stop.wait(1)
    Thread(target=poe2_lane,daemon=True,name='poe2-worker').start()
    if worker.monitor:
        Thread(target=worker.monitor.run, args=(stop,), daemon=True, name="worker-health").start()
    try:
        worker.run_forever(stop.is_set)
    finally:
        stop.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
