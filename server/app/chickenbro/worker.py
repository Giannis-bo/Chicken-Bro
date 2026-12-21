"""Execute durable Chat admissions outside the API process."""
import logging
import os
from threading import Event, Lock, Thread, Timer, current_thread

from server.app.chickenbro.application import ChatApplication
from server.app.chickenbro.durable import PostgresChatExecutions, ChatLeaseLost
from server.app.chickenbro.repository import PostgresChatRepository
from server.app.identity.domain import Principal

LOG = logging.getLogger(__name__)


class DraftWriter:
    """Persist the first delta immediately, then at 512 characters or 80 ms."""
    def __init__(self, write):
        self.write = write
        self.lock = Lock()
        self.first = True
        self.pending = ''
        self.timer = None
        self.error = None

    def append(self, text):
        with self.lock:
            if self.error:
                raise self.error
            self.pending += text
            if self.first or len(self.pending) >= 512:
                self.first = False
                self._flush_locked()
            elif self.timer is None:
                self.timer = Timer(0.08, self._on_timeout)
                self.timer.daemon = True
                self.timer.start()

    def _on_timeout(self):
        with self.lock:
            if current_thread() is self.timer:
                try:
                    self._flush_locked()
                except Exception as error:
                    self.error = error

    def _flush_locked(self):
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        if self.error:
            raise self.error
        if self.pending:
            text, self.pending = self.pending, ''
            self.write(text)

    def flush(self):
        with self.lock:
            self._flush_locked()


class ChatWorker:
    def __init__(self, connection_factory, codex=None, *, codex_factory=None, lease_seconds=30, monitor=None):
        self.monitor = monitor
        self.executions = PostgresChatExecutions(connection_factory)
        self.codex = codex
        self.codex_factory = codex_factory
        self.lease_seconds = lease_seconds

    def run_once(self):
        self.executions.recover()
        claim = self.executions.claim(lease_seconds=self.lease_seconds)
        if self.monitor:
            self.monitor.polled("chat")
        if claim is None:
            return False
        run_id, token = claim['run_id'], claim['lease_token']
        connect = self.executions.guarded_connection(run_id, token)
        stop = Event()

        def heartbeat():
            while not stop.wait(self.lease_seconds / 3):
                try:
                    self.executions.heartbeat(run_id, token, lease_seconds=self.lease_seconds)
                    if self.monitor:
                        self.monitor.progress("chat")
                except Exception:
                    LOG.warning('chat_lease_lost run_id=%s', run_id)
                    return

        pulse = Thread(target=heartbeat, daemon=True, name='chat-lease')
        pulse.start()
        try:
            repository = PostgresChatRepository(connect)
            with connect() as conn:
                with conn.cursor() as cur:
                    cur.execute("""SELECT id,user_id,conversation_id,user_message_id,
                        assistant_message_id,status,runtime_revision,public_error_code,
                        started_at,finished_at,idempotency_key FROM chat.agent_runs
                        WHERE id=%s AND user_id=%s""", (run_id,claim['user_id']))
                    run = repository._agent_run_from_row(cur.fetchone())
            principal = Principal(user_id=claim['user_id'], session_kind='web_cookie')
            codex = self.codex_factory(claim, connect) if self.codex_factory else self.codex
            application = ChatApplication(repository=repository, codex=codex)
            drafts = DraftWriter(lambda text: self.executions.append_draft(run_id, token, text))
            for event in application.execute_run(principal, run, flush_draft=drafts.flush):
                if event.event_type == 'delta':
                    drafts.append(event.text)
            self.executions.finish(run_id,token)
        except ChatLeaseLost:
            LOG.warning('chat_execution_fenced run_id=%s', run_id)
        except Exception as error:
            LOG.error('chat_worker_failed run_id=%s exception_type=%s',run_id,type(error).__name__)
            try:
                with connect() as conn:
                    with conn.cursor() as cur:
                        cur.execute("""UPDATE chat.agent_runs SET status='failed',finished_at=now(),
                            public_error_code='CODEX_EXECUTION_FAILED' WHERE id=%s AND status='streaming'""", (run_id,))
                self.executions.finish(run_id,token)
            except Exception:
                # A fresh worker/sweeper resolves expiry; no uncertain replay.
                LOG.warning('chat_terminal_deferred_to_lease_recovery run_id=%s',run_id)
        finally:
            stop.set()
            pulse.join()
        return True


def start_chat_workers(settings, connection_factory, stop, *, monitor=None):
    """Composition root for the Chat lane of the existing independent worker."""
    from server.app.chickenbro.worker_gateway import WorkerToolServer, ToolRecorder
    from server.app.chickenbro.source_gateway import ChickenbroSourceGateway, ServerConfiguredSourceQuery
    from server.app.chickenbro.wcl_source import WclRunReader
    from server.app.chickenbro.simulation_tools import SimulationToolGateway
    from server.app.chickenbro.codex_adapter import NativeCodexChatAdapter
    from server.app.simulation.application import SimulationApplication
    from server.app.simulation.repository import PostgresSimulationRepository
    from server.app.simulation.sources import CharacterSourceRouter
    from server.app.integrations.source_http import HttpxSourceGateway
    from server.app.simulation.readiness import SimcReadinessValidator, SimcRuntimeCapabilities
    from server.app.simulation.compiler import SimcProfileCompiler
    from server.app.poe2.application import Poe2Application
    from server.app.poe2.repository import PostgresPoe2Repository
    from server.app.poe2.engine import PobEngine
    from server.app.poe2.tools import Poe2ToolGateway
    from server.app.poe2.imports.application import ImportApplication
    from server.app.poe2.imports.repository import PostgresImportRepository

    port = int(os.environ.get('WOW_CHAT_WORKER_TOOL_PORT','28794'))
    if port not in (28794,18794,18796):
        raise ValueError('Chat worker tool port must be an allowlisted loopback port')
    host = WorkerToolServer(port)
    host.start()
    capabilities = SimcRuntimeCapabilities.from_env()
    def factory(claim, connect):
        from server.app.chickenbro.research_lifecycle import PostgresResearchBudget
        research = PostgresResearchBudget(connect, claim['user_id'], claim['run_id'])
        recorder = ToolRecorder(connect,claim['run_id'])
        simulation = SimulationApplication(repository=PostgresSimulationRepository(connect),
            source_router=CharacterSourceRouter(HttpxSourceGateway()),
            readiness_validator=SimcReadinessValidator(),
            compiler=SimcProfileCompiler(capabilities=capabilities),runtime_capabilities=capabilities)
        poe2 = Poe2Application(PostgresPoe2Repository(connect),PobEngine())
        return NativeCodexChatAdapter(
            source_gateway=host.register(ChickenbroSourceGateway(
                query_service=ServerConfiguredSourceQuery(wcl_reader=WclRunReader()), research_budget=research),recorder,'source'),
            simulation_gateway=host.register(SimulationToolGateway(simulation, research_budget=research),recorder,'simc'),
            poe2_gateway=host.register(Poe2ToolGateway(poe2, import_application=ImportApplication(PostgresImportRepository(connect)),research_budget=research),recorder,'poe2'),
            source_gateway_url=f'http://127.0.0.1:{port}/api/v2/internal/chickenbro/source-query',
            simulation_gateway_url=f'http://127.0.0.1:{port}/api/v2/internal/chickenbro/simc-tool',
            poe2_gateway_url=f'http://127.0.0.1:{port}/api/v2/internal/chickenbro/poe2-tool')

    def lane():
        worker = ChatWorker(connection_factory,codex_factory=factory,monitor=monitor)
        while not stop.is_set():
            try:
                if worker.run_once():
                    continue
            except Exception as error:
                LOG.error('chat_lane_error exception_type=%s',type(error).__name__)
            stop.wait(1)

    threads = [Thread(target=lane,daemon=True,name=f'chat-worker-{i}') for i in range(8)]
    for thread in threads:
        thread.start()
    return host,threads
