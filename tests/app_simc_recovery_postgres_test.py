"""Run against an isolated UTF8 test database with no unrelated workers."""
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from server.app.simulation.compiler import SimcProfileCompiler, scenario_hash
from server.app.simulation.domain import SimulationJob, SimulationJobStatus
from server.app.simulation.readiness import SimcReadinessValidator, SimcRuntimeCapabilities
from server.app.simulation.repository import PostgresSimulationRepository
from server.app.simulation.worker import RawSimulationExecution, SimulationResultParser, SimulationWorker
from server.app.worker.handlers import HandlerRegistry
from server.app.worker.leases import LostLeaseError
from server.app.worker.main import build_worker
from server.migrations.product.apply import apply_product_migrations
from tests.app_simulation_worker_test import FakeSimc, ready_fixture_snapshot


@unittest.skipUnless(os.environ.get("WOW_PG_TEST_DSN_V2"), "isolated PostgreSQL required")
class SimcRecoveryPostgresTest(unittest.TestCase):
    def setUp(self):
        import psycopg
        self.dsn = os.environ["WOW_PG_TEST_DSN_V2"]
        self.admin = lambda: psycopg.connect(self.dsn)
        user = uuid4()
        with psycopg.connect(self.dsn, autocommit=True) as db:
            apply_product_migrations(db, Path("server/migrations/product"))
            db.execute("INSERT INTO identity.users(id) VALUES (%s)", (user,))

        def connect():
            db = self.admin()
            db.execute("SET ROLE wow_app")
            return db

        self.repo = PostgresSimulationRepository(connect)
        snapshot = self.repo.save_snapshot_with_next_revision(
            replace(ready_fixture_snapshot(), user_id=user, id=uuid4()))
        now = datetime.now(timezone.utc)
        scenario = {"fightStyle": "Patchwerk", "desiredTargets": 1}
        caps = SimcRuntimeCapabilities(runtime_revision="simc:current:abc",
            compiler_revision="chickenbro-simc-compiler-v1", supported_specs=frozenset({("shaman", "elemental")}))
        self.job = SimulationJob(id=uuid4(), user_id=user, snapshot_id=snapshot.id,
            scenario_hash=scenario_hash(scenario), compiler_revision=caps.compiler_revision,
            runtime_revision=caps.runtime_revision, idempotency_key="debounce",
            status=SimulationJobStatus.QUEUED, public_error_code="", created_at=now, updated_at=now)
        self.repo.create_job_and_enqueue(self.job, payload={
            "snapshotId": str(snapshot.id), "scenario": scenario, "scenarioHash": self.job.scenario_hash,
            "compilerRevision": caps.compiler_revision, "runtimeRevision": caps.runtime_revision})
        self.addCleanup(self.close_fixture)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.dict(os.environ, {"WOW_APP_ENV": "test", "WOW_DATABASE_URL": self.dsn,
                "WOW_WORKER_V2_HEARTBEAT_PATH": str(Path(tmp.name) / "heartbeat.json")}):
            self.worker = build_worker(worker_id="same-worker", lease_seconds=30)
        self.queue = self.worker.queue
        self.engine = FakeSimc(RawSimulationExecution(0, "Player: Stormsample\nDPS=12345\n", "", caps.runtime_revision))
        self.simc = SimulationWorker(repository=self.repo, simc=self.engine, worker_id="same-worker",
            compiler=SimcProfileCompiler(capabilities=caps), readiness_validator=SimcReadinessValidator(),
            runtime_capabilities=caps, result_parser=SimulationResultParser())
        self.worker.handlers = HandlerRegistry()
        self.worker.handlers.register("simc", "run_simulation", self.simc.handle, settles_lease=True)

    def close_fixture(self):
        self.mark_queue_failed()
        with self.admin() as db, db.cursor() as cursor:
            self.repo.close_failed_queue_jobs(cursor, self.job.id)

    def mark_queue_failed(self):
        with self.admin() as db:
            db.execute("""UPDATE ops.job_queue SET status='failed',lease_owner='',lease_expires_at=NULL
                WHERE id=%s AND status IN ('queued','running')""", (self.job.id,))

    def state(self):
        with self.admin() as db:
            return db.execute("""SELECT q.status,j.status,j.public_error_code,
                (SELECT count(*) FROM simc.simulation_attempts WHERE job_id=j.id AND finished_at IS NULL),
                (SELECT count(*) FROM simc.simulation_results WHERE job_id=j.id)
                FROM ops.job_queue q JOIN simc.simulation_jobs j ON j.id=q.id WHERE j.id=%s""",
                (self.job.id,)).fetchone()

    def claim(self):
        lease = self.queue.claim(worker_id="same-worker", lease_seconds=30)
        self.assertEqual(lease.id, self.job.id)
        return lease

    def expire(self):
        with self.admin() as db:
            db.execute("UPDATE ops.job_queue SET lease_expires_at=now()-interval '1 second' WHERE id=%s", (self.job.id,))

    def test_last_result_transaction_rollback_closes_job_attempt_and_queue(self):
        save = self.repo._insert_result

        def reject_commit(cursor, result):
            save(cursor, result)
            cursor.execute("SELECT 1/0")

        with patch.object(self.repo, "_insert_result", reject_commit):
            for _ in range(3):
                self.assertTrue(self.worker.run_once())
        self.assertEqual(len(self.engine.inputs), 3)
        self.assertEqual(self.state(), ("failed", "failed", "SIMC_PERSISTENCE_FAILED", 0, 0))
        self.assertFalse(self.worker.run_once())

    def test_history_uses_one_snapshot_and_bounded_queries_even_without_legacy_commands(self):
        import psycopg
        from server.app.identity.domain import Principal
        from server.app.simulation.application import SimulationApplication, SimulationApplicationError
        statements, connections = [], []
        class Meter(psycopg.Cursor):
            def execute(self, sql, *args, **kwargs):
                statements.append(sql)
                return super().execute(sql, *args, **kwargs)
        def connect():
            connections.append(1)
            return psycopg.connect(self.dsn, options='-c role=wow_app', cursor_factory=Meter)
        app = SimulationApplication(repository=PostgresSimulationRepository(connect), compiler=None,
            source_router=None, readiness_validator=None, runtime_capabilities=None)
        owner = Principal(self.job.user_id, 'web_cookie')
        self.assertTrue(self.worker.run_once())
        with self.admin() as db:
            db.execute("""INSERT INTO simc.simulation_jobs (id,user_id,snapshot_id,scenario_hash,compiler_revision,
                    runtime_revision,idempotency_key,status,created_at,updated_at)
                SELECT gen_random_uuid(),user_id,snapshot_id,scenario_hash,compiler_revision,
                    runtime_revision,'legacy-'||g,'failed',created_at,updated_at-interval '1 day'
                FROM simc.simulation_jobs CROSS JOIN generate_series(1,51) g WHERE id=%s""", (self.job.id,))
        page = app.list_jobs(owner, limit=50)
        self.assertEqual(len(connections), 1)
        self.assertLessEqual(len(statements), 4)
        self.assertEqual(page.items[0].job.id, self.job.id)
        self.assertEqual(page.items[0].result.primary_metric_value, 12345)
        self.assertEqual(page.items[0].scenario['desiredTargets'], 1)
        self.assertTrue(all(item.scenario is None for item in page.items[1:]))
        tail = app.list_jobs(owner, page.next_cursor, limit=50)
        self.assertEqual(len({row.job.id for row in (*page.items, *tail.items)}), 52)
        self.assertIsNone(tail.next_cursor)
        self.assertFalse(app.list_jobs(Principal(uuid4(), 'web_cookie'), page.next_cursor).items)
        with self.admin() as db:
            db.execute("UPDATE ops.job_queue SET payload_json='{}'::jsonb WHERE id=%s", (self.job.id,))
        with self.assertRaisesRegex(SimulationApplicationError, 'SIMC_SCENARIO_INVALID'):
            app.list_jobs(owner)

    def test_old_failed_queue_is_reconciled_once_without_reexecuting(self):
        claim = self.claim()
        self.repo.begin_job_attempt(self.job.id, worker_id="same-worker", attempt_number=claim.attempt,
                                    now=datetime.now(timezone.utc))
        self.mark_queue_failed()
        self.assertFalse(self.worker.run_once())
        self.assertEqual(self.state()[0:2], ("failed", "failed"))
        self.assertEqual(self.state()[3:], (0, 0))
        self.assertEqual(self.repo.reconcile_failed_jobs(), 0)
        self.assertFalse(self.engine.inputs)

    def test_terminal_queue_update_rolls_back_with_failed_repair(self):
        import psycopg
        claim = self.claim()
        self.repo.begin_job_attempt(claim.id, worker_id="same-worker", attempt_number=claim.attempt,
                                    now=datetime.now(timezone.utc))
        def interrupt(cursor, job_id):
            self.assertEqual(self.repo.close_failed_queue_jobs(cursor, job_id), 1)
            cursor.execute("SELECT 1/0")
        with patch.object(self.queue, "_on_terminal_failure", interrupt), \
                self.assertRaises(psycopg.errors.DivisionByZero):
            self.queue.fail(claim.id, worker_id="same-worker", attempt=claim.attempt,
                            error_code="SIMC_PERSISTENCE_FAILED", retryable=False)
        self.assertEqual(self.state(), ("running", "running", "", 1, 0))
        self.queue.fail(claim.id, worker_id="same-worker", attempt=claim.attempt,
                        error_code="SIMC_PERSISTENCE_FAILED", retryable=False)
        self.assertEqual(self.state(), ("failed", "failed", "SIMC_PERSISTENCE_FAILED", 0, 0))

    def test_expired_and_superseded_attempts_cannot_extend_or_acknowledge(self):
        first = self.claim()
        self.expire()
        for takeover in (False, True):
            if takeover:
                self.assertEqual(self.claim().attempt, 2)
            for operation, kwargs in (("heartbeat", {"lease_seconds": 30}), ("succeed", {}),
                    ("fail", {"error_code": "LATE_ERROR", "retryable": False})):
                with self.subTest(takeover=takeover, operation=operation), self.assertRaises(LostLeaseError):
                    getattr(self.queue, operation)(first.id, worker_id="same-worker", attempt=first.attempt, **kwargs)
            with self.assertRaises(LostLeaseError):
                self.repo.begin_job_attempt(first.id, worker_id="same-worker", attempt_number=first.attempt,
                                            now=datetime.now(timezone.utc))
        self.assertEqual(self.state(), ("running", "queued", "", 0, 0))

    def test_handler_terminal_commit_needs_no_second_ack(self):
        with patch.object(self.queue, "succeed", side_effect=AssertionError("second ACK")):
            self.assertTrue(self.worker.run_once())
        self.assertEqual(self.state(), ("succeeded", "succeeded", "", 0, 1))

    def test_terminal_business_failure_settles_queue_before_handler_returns(self):
        claim = self.claim()
        job, attempt_id = self.repo.begin_job_attempt(claim.id, worker_id="same-worker",
            attempt_number=claim.attempt, now=datetime.now(timezone.utc))
        self.repo.complete_job_failure(job, attempt_id, worker_id="same-worker", attempt_number=claim.attempt,
            status=SimulationJobStatus.FAILED, error_code="SIMC_INVALID_RESULT", return_code=1,
            finished_at=datetime.now(timezone.utc))
        self.assertEqual(self.state(), ("failed", "failed", "SIMC_INVALID_RESULT", 0, 0))
        with self.assertRaises(LostLeaseError):
            self.queue.succeed(claim.id, worker_id="same-worker", attempt=claim.attempt)

    def test_terminal_failure_after_committed_result_does_not_downgrade_it(self):
        claim = self.claim()
        self.assertEqual(self.simc.handle(claim), SimulationJobStatus.SUCCEEDED)
        self.assertEqual(self.state(), ("succeeded", "succeeded", "", 0, 1))
        with self.assertRaises(LostLeaseError):
            self.queue.fail(claim.id, worker_id="same-worker", attempt=claim.attempt,
                            error_code="ACK_FAILED", retryable=False)
        self.assertEqual(self.state(), ("succeeded", "succeeded", "", 0, 1))
        self.assertEqual(self.repo.reconcile_failed_jobs(), 0)

    def test_superseded_same_name_domain_attempt_cannot_downgrade_new_result(self):
        first = self.claim()
        job, attempt_id = self.repo.begin_job_attempt(first.id, worker_id="same-worker",
            attempt_number=first.attempt, now=datetime.now(timezone.utc))
        self.expire()
        replacement = self.claim()
        self.assertEqual(self.simc.handle(replacement), SimulationJobStatus.SUCCEEDED)
        with self.assertRaises(LostLeaseError):
            self.repo.complete_job_failure(job, attempt_id, worker_id="same-worker", attempt_number=first.attempt,
                status=SimulationJobStatus.FAILED, error_code="LATE", return_code=1,
                finished_at=datetime.now(timezone.utc))
        with self.assertRaises(LostLeaseError):
            self.queue.succeed(job.id, worker_id="same-worker", attempt=replacement.attempt)
        self.assertEqual(self.state(), ("succeeded", "succeeded", "", 0, 1))
        self.assertEqual(self.repo.get_job(job.user_id, job.id).status, SimulationJobStatus.SUCCEEDED)

    def test_lease_expires_while_ack_waits_for_row_lock(self):
        claim = self.claim()
        with self.admin() as setup:
            setup.execute("""UPDATE ops.job_queue SET lease_expires_at=clock_timestamp()+interval '1 second'
                             WHERE id=%s""", (claim.id,))
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.admin() as blocker:
                blocker.execute("SELECT id FROM ops.job_queue WHERE id=%s FOR UPDATE", (claim.id,))
                ack = pool.submit(self.queue.succeed, claim.id, worker_id="same-worker", attempt=claim.attempt)
                blocker.execute("SELECT pg_sleep(1.1)")
                self.assertFalse(ack.done())
            with self.assertRaises(LostLeaseError):
                ack.result(timeout=5)
        self.assertEqual(self.state()[:2], ("running", "queued"))

    def test_terminal_callback_cannot_commit_after_waiting_out_the_lease(self):
        claim = self.claim()
        self.repo.begin_job_attempt(claim.id, worker_id="same-worker",
            attempt_number=claim.attempt, now=datetime.now(timezone.utc))
        with self.admin() as db:
            db.execute("""UPDATE ops.job_queue SET lease_expires_at=clock_timestamp()+interval '1 second'
                          WHERE id=%s""", (claim.id,))
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.admin() as blocker:
                blocker.execute("SELECT id FROM simc.simulation_jobs WHERE id=%s FOR SHARE", (claim.id,))
                write = pool.submit(self.queue.fail, claim.id, worker_id="same-worker",
                    attempt=claim.attempt, error_code="SIMC_PERSISTENCE_FAILED", retryable=False)
                blocker.execute("SELECT pg_sleep(1.2)")
                self.assertFalse(write.done())
            with self.assertRaises(LostLeaseError):
                write.result(timeout=5)
        self.assertEqual(self.state(), ("running", "running", "", 1, 0))
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.state(), ("succeeded", "succeeded", "", 0, 1))

    def test_lease_expires_while_business_write_waits_for_a_different_row_lock(self):
        claim = self.claim()
        job, attempt_id = self.repo.begin_job_attempt(claim.id, worker_id="same-worker",
            attempt_number=claim.attempt, now=datetime.now(timezone.utc))
        with self.admin() as setup:
            setup.execute("""UPDATE ops.job_queue SET lease_expires_at=clock_timestamp()+interval '1 second'
                             WHERE id=%s""", (claim.id,))
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.admin() as blocker:
                blocker.execute("SELECT id FROM simc.simulation_jobs WHERE id=%s FOR SHARE", (claim.id,))
                write = pool.submit(self.repo.complete_job_failure, job, attempt_id, worker_id="same-worker",
                    attempt_number=claim.attempt, status=SimulationJobStatus.FAILED, error_code="LATE",
                    return_code=1, finished_at=datetime.now(timezone.utc))
                blocker.execute("SELECT pg_sleep(1.2)")
                self.assertFalse(write.done())
            with self.assertRaises(LostLeaseError):
                write.result(timeout=5)
        self.assertEqual(self.state(), ("running", "running", "", 1, 0))
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.state(), ("succeeded", "succeeded", "", 0, 1))
