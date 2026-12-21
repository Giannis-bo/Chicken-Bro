import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from uuid import uuid4

from server.app.platform.worker_heartbeat import WorkerHeartbeatWriter
from server.migrations.product.apply import apply_product_migrations


@unittest.skipUnless(os.environ.get("WOW_PG_TEST_DSN_V2"), "isolated PostgreSQL required")
class WorkerLanePostgresTest(unittest.TestCase):
    def test_delayed_build_import_degrades_only_poe2_and_consumption_clears_the_backlog(self):
        import psycopg
        from server.app.identity.domain import Principal
        from server.app.platform.config import AppSettings
        from server.app.platform.health import _worker_states
        from server.app.poe2.application import Poe2Application
        from server.app.poe2.repository import PostgresPoe2Repository
        from server.app.poe2.worker import Poe2Worker
        from server.app.worker.monitor import WorkerLaneMonitor
        from tests.app_poe2_jobs_postgres_test import FakeEngine, XML
        dsn = os.environ["WOW_PG_TEST_DSN_V2"]
        owner = Principal(uuid4(), "web_cookie")
        with psycopg.connect(dsn, autocommit=True) as db:
            apply_product_migrations(db, Path("server/migrations/product"))
            db.execute("INSERT INTO identity.users(id) VALUES (%s)", (owner.user_id,))

        def connect():
            db = psycopg.connect(dsn)
            db.execute("SET ROLE wow_app")
            return db

        repo = PostgresPoe2Repository(connect)
        app = Poe2Application(repo, FakeEngine())
        try:
            task = app.enqueue_build_import(owner, XML, idempotency_key="lane-check")
            with psycopg.connect(dsn) as db:
                db.execute("UPDATE poe2.build_import_requests SET created_at=now()-interval '3 minutes' WHERE id=%s", (task.id,))
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "heartbeat"
                settings = AppSettings(environment="test", database_url=dsn, worker_heartbeat_path=str(path))
                writer = WorkerHeartbeatWriter(path=path, environment="test", worker_id="lane-check")
                monitor = WorkerLaneMonitor(connect, writer, durable=False)
                for lane in ("simc", "poe2", "poe2_import"):
                    monitor.polled(lane)
                monitor.publish()
                states = _worker_states(settings, require_lanes=True)
                self.assertEqual({k: v.code for k, v in states.items() if v.status != "ready"},
                                 {"worker_poe2": "WORKER_QUEUE_DELAYED"})
                self.assertTrue(Poe2Worker(repo, FakeEngine(), monitor=monitor).run_once())
                monitor.publish()
                self.assertEqual(_worker_states(settings, require_lanes=True)["worker_poe2"].status, "ready")
                self.assertEqual(json.loads(path.read_text())["lanes"]["poe2"]["queued"], 0)
        finally:
            with psycopg.connect(dsn) as db:
                db.execute("DELETE FROM identity.users WHERE id=%s", (owner.user_id,))

    def test_individual_consumers_can_stall_and_resume_while_simc_keeps_polling(self):
        import psycopg
        from server.app.chickenbro.worker import ChatWorker
        from server.app.platform.config import AppSettings
        from server.app.platform.health import _worker_states
        from server.app.platform.postgres import PostgresConnectionFactory
        from server.app.poe2.imports.repository import PostgresImportRepository
        from server.app.poe2.imports.worker import ImportWorker
        from server.app.poe2.repository import PostgresPoe2Repository
        from server.app.poe2.worker import Poe2Worker
        from server.app.worker.main import build_worker

        dsn = os.environ["WOW_PG_TEST_DSN_V2"]
        with psycopg.connect(dsn, autocommit=True) as db:
            apply_product_migrations(db, Path("server/migrations/product"))
        with tempfile.TemporaryDirectory() as folder:
            settings = AppSettings(environment="test", database_url=dsn, chat_durable_enabled=True,
                                   worker_heartbeat_path=str(Path(folder) / "heartbeat"))
            simc = build_worker(settings=settings, worker_id="lane-test", lease_seconds=30, monitor_lanes=True)
            monitor = simc.monitor
            connect = PostgresConnectionFactory(settings).connection
            lanes = {"simc": simc, "chat": ChatWorker(connect, monitor=monitor),
                     "poe2": Poe2Worker(PostgresPoe2Repository(connect), None, monitor=monitor),
                     "poe2_import": ImportWorker(PostgresImportRepository(connect), None, monitor=monitor)}
            for pause in ("chat", "poe2", "poe2_import"):
                with self.subTest(pause=pause):
                    monitor.clock = lambda: time.time() - settings.worker_heartbeat_ttl_seconds - 5
                    self.assertFalse(lanes[pause].run_once())
                    monitor.clock = time.time
                    for name, consumer in lanes.items():
                        if name != pause:
                            self.assertFalse(consumer.run_once())
                    monitor.publish()
                    states = _worker_states(settings, require_lanes=True)
                    self.assertEqual({k: v.code for k, v in states.items() if v.status != "ready"},
                                     {"worker_" + pause: "WORKER_POLL_STALE"})
                    self.assertFalse(lanes[pause].run_once())
                    monitor.publish()
                    self.assertTrue(all(s.status == "ready" for s in _worker_states(settings, require_lanes=True).values()))

    def test_chat_renewal_and_another_poll_cannot_hide_one_stalled_execution(self):
        import psycopg
        from server.app.chickenbro.application import ChatApplication
        from server.app.chickenbro.durable import PostgresChatExecutions
        from server.app.chickenbro.repository import PostgresChatRepository
        from server.app.identity.domain import Principal
        from server.app.platform.config import AppSettings
        from server.app.platform.health import _worker_states
        from server.app.worker.monitor import WorkerLaneMonitor
        from tests.app_chickenbro_application_test import FakeCodex
        dsn = os.environ["WOW_PG_TEST_DSN_V2"]
        owner = Principal(uuid4(), "web_cookie")
        with psycopg.connect(dsn, autocommit=True) as db:
            apply_product_migrations(db, Path("server/migrations/product"))
            db.execute("INSERT INTO identity.users(id) VALUES (%s)", (owner.user_id,))

        def connect():
            db = psycopg.connect(dsn)
            db.execute("SET ROLE wow_app")
            return db

        app = ChatApplication(repository=PostgresChatRepository(connect, durable=True), codex=FakeCodex([]))
        conversation = app.create_conversation(owner, idempotency_key="stall-create")
        stream = app.start_delivery(owner, conversation.id, "问题", client_message_id="stall-client",
                                    idempotency_key="stall-message")
        run = next(stream).run_id
        stream.close()
        executions = PostgresChatExecutions(connect)
        try:
            claim = executions.claim()
            self.assertEqual(str(claim["run_id"]), str(run))
            with connect() as db:
                db.execute("UPDATE chat.executions SET execution_started_at=now()-interval '10 minutes' WHERE run_id=%s",
                           (run,))
            executions.heartbeat(run, claim["lease_token"])
            self.assertIsNone(executions.claim())
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "heartbeat"
                settings = AppSettings(environment="test", database_url=dsn, chat_durable_enabled=True,
                                       worker_heartbeat_path=str(path))
                writer = WorkerHeartbeatWriter(path=path, environment="test", worker_id="lane-check")
                monitor = WorkerLaneMonitor(connect, writer, durable=True)
                for name in ("simc", "chat", "poe2", "poe2_import"):
                    monitor.polled(name)
                monitor.progress("chat")
                monitor.publish()
                sample = json.loads(path.read_text())["lanes"]["chat"]
                self.assertGreaterEqual(sample["oldestInFlightSeconds"], 600)
                self.assertEqual(sample["expiredLeases"], 0)
                states = _worker_states(settings, require_lanes=True)
                self.assertEqual({k: v.code for k, v in states.items() if v.status != "ready"},
                                 {"worker_chat": "WORKER_EXECUTION_STALLED"})
        finally:
            with connect() as db:
                db.execute("UPDATE chat.executions SET lease_expires_at=now() WHERE run_id=%s AND stage='running'", (run,))
            executions.recover(owner.user_id)

    def test_queue_measurements_are_private_and_independent_of_consumer_polling(self):
        import psycopg
        from server.app.worker.monitor import WorkerLaneMonitor
        dsn = os.environ["WOW_PG_TEST_DSN_V2"]
        with psycopg.connect(dsn, autocommit=True) as db:
            apply_product_migrations(db, Path("server/migrations/product"))

        def connect():
            db = psycopg.connect(dsn)
            db.execute("SET ROLE wow_app")
            return db

        now = [1234567800]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "heartbeat"
            writer = WorkerHeartbeatWriter(path=path, environment="test", worker_id="sampling-test")
            monitor = WorkerLaneMonitor(connect, writer, durable=True, clock=lambda: now[0])
            for lane in ("poe2", "simc", "chat", "poe2_import"):
                monitor.polled(lane)
            monitor.publish()
            first = json.loads(path.read_text())["lanes"]
            self.assertEqual(set(first), {"poe2", "simc", "chat", "poe2_import"})
            jobs = [uuid4(), uuid4()]
            try:
                with psycopg.connect(dsn) as db:
                    db.execute("""INSERT INTO ops.job_queue(id,domain,command_type,status,available_at)
                        VALUES (%s,'simc','run_simulation','queued',now()-interval '150 seconds')""", (jobs[0],))
                    db.execute("""INSERT INTO ops.job_queue(id,domain,command_type,status,lease_owner,lease_expires_at)
                        VALUES (%s,'simc','run_simulation','running','isolated',now()-interval '1 second')""", (jobs[1],))
                now[0] += 55
                monitor.polled("simc")
                monitor.progress("chat")
                monitor.publish()
                data = json.loads(path.read_text())["lanes"]
                self.assertEqual(data["poe2"]["lastPollAt"], now[0]-55)
                self.assertEqual(data["chat"]["lastProgressAt"], now[0])
                self.assertEqual(data["chat"]["lastPollAt"], now[0]-55)
                self.assertEqual(data["simc"]["queued"], first["simc"]["queued"]+1)
                self.assertEqual(data["simc"]["inFlight"], first["simc"]["inFlight"]+1)
                self.assertEqual(data["simc"]["expiredLeases"], first["simc"]["expiredLeases"]+1)
                self.assertGreaterEqual(data["simc"]["oldestPendingSeconds"], 150)
                self.assertGreaterEqual(data["simc"]["oldestInFlightSeconds"], 0)
                self.assertNotIn(str(jobs[0]), path.read_text())
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            finally:
                with psycopg.connect(dsn) as db:
                    db.execute("UPDATE ops.job_queue SET status='failed' WHERE id=ANY(%s)", (jobs,))

    def test_time_waiting_for_the_player_is_not_character_queue_delay(self):
        import psycopg
        from server.app.worker.monitor import WorkerLaneMonitor
        dsn = os.environ["WOW_PG_TEST_DSN_V2"]
        user = uuid4()
        with psycopg.connect(dsn, autocommit=True) as db:
            apply_product_migrations(db, Path("server/migrations/product"))
            db.execute("INSERT INTO identity.users(id) VALUES (%s)", (user,))
        try:
            with psycopg.connect(dsn) as db:
                db.execute("""INSERT INTO poe2.character_imports
                    (id,user_id,provider,canonical_url,status,created_at,updated_at)
                    VALUES (%s,%s,'ninja','','queued',now()-interval '1 day',now())""", (uuid4(), user))
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "heartbeat"
                writer = WorkerHeartbeatWriter(path=path, environment="test", worker_id="lane-check")
                monitor = WorkerLaneMonitor(lambda: psycopg.connect(dsn), writer, durable=False)
                monitor.publish()
                sample = json.loads(path.read_text())["lanes"]["poe2_import"]
                self.assertEqual(sample["queued"], 1)
                self.assertLess(sample["oldestPendingSeconds"], 30)
        finally:
            with psycopg.connect(dsn) as db:
                db.execute("DELETE FROM identity.users WHERE id=%s", (user,))
