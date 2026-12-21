import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from server.app.main import create_app
from server.app.platform.config import AppSettings
from server.app.platform.health import ComponentState, default_readiness_registry
from server.app.platform.worker_heartbeat import WorkerHeartbeatWriter


class WorkerLaneReadinessTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "heartbeat"
        self.env = {"WOW_APP_ENV": "test", "WOW_DATABASE_URL": "postgresql://unused",
                    "WOW_CHAT_DURABLE_ENABLED": "1", "WOW_WORKER_V2_HEARTBEAT_PATH": str(self.path)}
        self.settings = AppSettings.from_env(self.env)
        self.now = int(datetime.now(timezone.utc).timestamp())
        self.writer = WorkerHeartbeatWriter(path=self.path, environment="test", worker_id="worker")
        self.lanes = {lane: {"lastPollAt": self.now, "lastProgressAt": self.now, "queued": 0,
                            "oldestPendingSeconds": 0, "inFlight": 0, "oldestInFlightSeconds": 0, "expiredLeases": 0}
                      for lane in ("simc", "chat", "poe2", "poe2_import")}

    def report(self, *, legacy=False):
        self.writer.write()
        if not legacy:
            data = json.loads(self.path.read_text())
            data.update(schemaVersion="chickenbro-worker-heartbeat-v2", lanes=self.lanes)
            self.path.write_text(json.dumps(data))
        with patch("server.app.platform.health.database_probe", return_value=lambda: ComponentState("ready", "")):
            registry = default_readiness_registry(self.settings, self.env)
        response = TestClient(create_app(settings=self.settings, readiness_registry=registry)).get("/api/v2/health/readiness")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("lastPollAt", response.text)
        self.assertNotIn("expiredLeases", response.text)
        return response.json()["components"]

    def test_process_heartbeat_cannot_mask_absent_chat_consumer(self):
        states = self.report(legacy=True)
        self.assertEqual(states["worker"]["status"], "ready")
        self.assertEqual(states.get("worker_chat", {}).get("status"), "partial")

    def test_idle_is_healthy_but_stalled_chat_does_not_block_other_lanes(self):
        self.lanes["chat"].update(lastPollAt=self.now-60, lastProgressAt=self.now-60)
        states = self.report()
        self.assertEqual(states.get("worker_chat"), {"status":"partial","code":"WORKER_POLL_STALE"})
        for key in ("worker", "worker_simc", "worker_poe2", "worker_poe2_import"):
            self.assertEqual(states[key]["status"], "ready")
        self.lanes["chat"].update(lastPollAt=self.now, lastProgressAt=self.now)
        self.assertEqual(self.report()["worker_chat"]["status"], "ready")

    def test_active_jobs_get_their_lease_but_stale_queue_or_expired_lease_degrades(self):
        self.lanes["poe2"].update(lastPollAt=self.now-50, lastProgressAt=self.now-50, inFlight=1)
        self.lanes["simc"].update(queued=2, oldestPendingSeconds=180)
        self.lanes["poe2_import"].update(inFlight=1, expiredLeases=1)
        states = self.report()
        self.assertEqual(states.get("worker_poe2", {}).get("status"), "ready")
        self.assertEqual(states["worker_simc"]["code"], "WORKER_QUEUE_DELAYED")
        self.assertEqual(states["worker_poe2_import"]["code"], "WORKER_LEASE_EXPIRED")
        self.lanes["poe2"].update(lastProgressAt=self.now-90, lastPollAt=self.now-90)
        self.assertEqual(self.report()["worker_poe2"]["code"], "WORKER_POLL_STALE")

    def test_durable_configuration_must_match_both_ways(self):
        chat = self.lanes.pop("chat")
        self.assertEqual(self.report().get("worker_chat", {}).get("code"), "WORKER_CHAT_MODE_MISMATCH")
        self.env["WOW_CHAT_DURABLE_ENABLED"] = "0"
        self.settings = AppSettings.from_env(self.env)
        self.assertNotIn("worker_chat", self.report())
        self.lanes["chat"] = chat
        self.assertEqual(self.report()["worker_chat"]["code"], "WORKER_CHAT_MODE_MISMATCH")

    def test_lease_renewals_do_not_hide_stalled_execution_even_if_other_chat_threads_poll(self):
        self.lanes["simc"].update(inFlight=1, oldestInFlightSeconds=91, lastPollAt=self.now-91)
        self.lanes["chat"].update(inFlight=2, oldestInFlightSeconds=541)
        states = self.report()
        for name in ("simc", "chat"):
            self.assertEqual(states["worker_" + name]["code"], "WORKER_EXECUTION_STALLED")
        self.lanes["simc"].update(oldestInFlightSeconds=48, lastPollAt=self.now-48)
        self.lanes["chat"].update(oldestInFlightSeconds=470)
        for name, state in self.report().items():
            if name.startswith("worker"):
                self.assertEqual(state["status"], "ready", name)

    def test_invalid_lane_data_never_makes_the_lane_ready(self):
        self.lanes["chat"]["inFlight"] = -1
        self.lanes["simc"]["lastPollAt"] = self.now+100
        self.lanes["poe2"] = {}
        self.lanes.pop("poe2_import")
        states = self.report()
        for key in ("worker_chat", "worker_simc", "worker_poe2", "worker_poe2_import"):
            self.assertEqual(states.get(key, {}).get("status"), "partial", key)

    def test_invalid_durable_flag_is_rejected_before_startup(self):
        with self.assertRaisesRegex(ValueError, "WOW_CHAT_DURABLE_ENABLED"):
            AppSettings.from_env({**self.env, "WOW_CHAT_DURABLE_ENABLED": "yes"})

    def test_api_startup_reports_durable_mode_mismatch_before_the_first_probe(self):
        self.lanes.pop("chat")
        self.writer.write(lanes=self.lanes)
        with self.assertLogs("server.app.platform.health", level="WARNING") as logs:
            create_app(settings=self.settings, readiness_environment=self.env)
        self.assertIn("WORKER_CHAT_MODE_MISMATCH", logs.output[0])
        self.assertNotIn(str(self.path), logs.output[0])

    def test_single_simc_run_does_not_overwrite_the_managed_web_heartbeat(self):
        from server.app.worker.main import build_worker
        self.writer.write(lanes=self.lanes)
        previous = self.path.read_bytes()
        worker = build_worker(settings=self.settings, worker_id="single-run", lease_seconds=30, monitor_lanes=False)
        with patch.object(worker.queue, "claim", return_value=None), patch.object(worker, "reconcile", return_value=0):
            self.assertFalse(worker.run_once())
        self.assertEqual(self.path.read_bytes(), previous)
