"""Cloud-only two-owner workload. Needs a private, empty PostgreSQL database and fixture."""
import fcntl
import json
import logging
import math
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Barrier, Event
from uuid import UUID, uuid4

import psycopg
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.app.api.dependencies import poe2_application, require_mutating_principal, require_principal
from server.app.api.errors import ApiProblem, api_problem_handler
from server.app.api.routes.poe2 import router
from server.app.chickenbro.repository import PostgresChatRepository
from server.app.chickenbro.research_lifecycle import PostgresResearchBudget
from server.app.identity.domain import Principal
from server.app.poe2.application import Poe2Application
from server.app.poe2.engine import PobEngine
from server.app.poe2.repository import PostgresPoe2Repository
from server.app.poe2.worker import Poe2Worker
from server.migrations.product.apply import apply_product_migrations


class Timings(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        if record.getMessage().startswith("poe2_engine "):
            self.records.append(dict(item.split("=") for item in record.getMessage().split()[1:]))

    def report(self):
        rows = [r for r in self.records if r["outcome"] == "completed"]
        def p95(field):
            return sorted(int(r[field]) for r in rows)[math.ceil(len(rows)*0.95)-1]
        return {"engine_calls": len(self.records), "completed_calls": len(rows),
                "busy": sum(r["outcome"] == "busy" for r in self.records),
                "wait_p95_ms": p95("wait_ms"), "execute_p95_ms": p95("execute_ms")}


def client(app, owner):
    api = FastAPI()
    api.include_router(router)
    api.add_exception_handler(ApiProblem, api_problem_handler)
    api.dependency_overrides[require_mutating_principal] = lambda: owner
    api.dependency_overrides[require_principal] = lambda: owner
    api.dependency_overrides[poe2_application] = lambda: app
    return TestClient(api)


def run(rounds=6):
    url = os.environ["P1_MIXED_DATABASE"]
    a, b = [Principal(uuid4(), "web_cookie") for _ in range(2)]
    with psycopg.connect(url, autocommit=True) as db:
        if not db.execute("""SELECT inet_server_addr() IS NULL AND current_database() LIKE 'p1_mixed_%'
                             AND to_regnamespace('identity') IS NULL""").fetchone()[0]:
            raise RuntimeError("a fresh socket-only p1_mixed_* database is required")
        apply_product_migrations(db, Path("server/migrations/product"))
        db.execute("INSERT INTO identity.users(id) VALUES (%s),(%s)", (a.user_id, b.user_id))

    def connect():
        connection = psycopg.connect(url)
        connection.execute("SET ROLE wow_app")
        return connection

    chat = PostgresChatRepository(connect)
    conversation = uuid4()
    chat.create_conversation(a.user_id, conversation, "POE2", datetime.now(timezone.utc), game="poe2")
    _, turn = chat.start_message_run(a.user_id, conversation, "比较构筑", str(uuid4()), str(uuid4()),
                                     datetime.now(timezone.utc), runtime_revision="test")
    budget = PostgresResearchBudget(connect, a.user_id, turn.id)
    repo = PostgresPoe2Repository(connect)
    engine = PobEngine()
    app = Poe2Application(repo, engine)
    worker = Poe2Worker(repo, engine)
    source = Path(os.environ["POE2_LIVE_FIXTURE"]).read_text()
    build = app.import_build(a, source, idempotency_key="original")
    api_a, api_b = client(app, a), client(app, b)
    assert api_b.get(f"/api/v2/poe2/builds/{build.id}/tree").status_code == 404
    timings = Timings()
    logging.getLogger("server.app.poe2.engine").addHandler(timings)

    def submit(i, key):
        def reserve(fingerprint, cursor):
            assert budget.reserve_poe2(fingerprint, cursor=cursor) is None
        return app.submit_job(a, build.id, {"level": 80+i}, key, reuse=True, admit=reserve)

    def finish(job, import_done=None):
        deadline = time.monotonic()+120
        while time.monotonic() < deadline:
            ran = worker.run_once()
            saved = app.read_job(a, job.id)
            if saved.status.value == "queued" or (import_done and not import_done.is_set()):
                if not ran:
                    time.sleep(0.2)
                continue
            assert saved.status.value == "succeeded", saved.public_error_code
            assert saved.result["inputSha256"] == build.input_sha256
            assert saved.result["stats"]["Life"] > 0
            assert repo.get_job(b.user_id, job.id) is None
            return saved.attempt_count
        raise TimeoutError("job did not finish")

    # Hold the private engine lock across one attempt per entry point.
    def web_job(i):
        response = api_a.post("/api/v2/poe2/jobs", json={"buildId": str(build.id),
            "changes": {"level": 80+i}, "idempotencyKey": f"web-replay-{i}"})
        assert response.status_code == 202
        return app.read_job(a, UUID(response.json()["id"]))

    forced = submit(0, "forced")
    with open(os.environ["POE2_ENGINE_LOCK"], "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert worker.run_once()
    assert app.read_job(a, forced.id).status.value == "queued"
    assert web_job(0).id == forced.id
    assert submit(0, "retry").id == forced.id
    assert finish(forced) == 2
    assert web_job(0).id == forced.id
    web_first = web_job(-1)
    with open(os.environ["POE2_ENGINE_LOCK"], "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert worker.run_once()
    assert app.read_job(a, web_first.id).status.value == "queued"
    assert submit(-1, "chat-replay").id == web_first.id
    assert finish(web_first) == 2
    assert submit(-1, "chat-replay").id == web_first.id
    assert budget.poe2_status()["turnAttemptsUsed"] == 1
    assert timings.report()["busy"] == 2
    print("forced", json.dumps(timings.report()), flush=True)
    timings.records.clear()

    def tree():
        r = api_a.get(f"/api/v2/poe2/builds/{build.id}/tree")
        assert r.status_code == 200 and r.json()["buildId"] == str(build.id)
        assert r.headers["cache-control"] == "private, no-store"

    legacy = os.environ.get("P1_MIXED_LEGACY") == "1"
    receipts = []
    history_ms = []
    def save_copy(i, done):
        body = {"source": source, "idempotencyKey": f"copy-{i}"}
        path = "/api/v2/poe2/builds" if legacy else "/api/v2/poe2/build-imports"
        started = time.monotonic()
        for attempt in range(3):
            response = api_b.post(path, json=body)
            if response.status_code == (201 if legacy else 202):
                break
            assert response.json()["error"]["code"] in ("POE2_ENGINE_BUSY", "POE2_IMPORT_PENDING")
            time.sleep(2)
        receipts.append(round((time.monotonic()-started)*1000))
        read_start = time.monotonic()
        history = api_b.get("/api/v2/poe2/builds")
        history_ms.append(round((time.monotonic()-read_start)*1000))
        assert history.status_code == 200
        if not legacy:
            assert history.json()["pendingImport"]["id"] == response.json()["id"]
        # Lose the first success response, then retry this same intent.
        replay = api_b.post(path, json=body)
        assert replay.status_code == (201 if legacy else 202) and replay.json()["id"] == response.json()["id"]
        if legacy:
            saved = UUID(replay.json()["id"])
        else:
            get = path + "/" + replay.json()["id"]
            assert api_a.get(get).status_code == 404
            while time.monotonic()-started < 110:
                current = api_b.get(get)
                assert current.status_code == 200
                if current.json()["status"] == "succeeded":
                    break
                assert current.json()["status"] in ("queued", "running")
                time.sleep(0.5)
            assert current.json()["status"] == "succeeded"
            saved = UUID(current.json()["build"]["id"])
            assert api_b.post(path, json=body).json()["build"]["id"] == str(saved)
        assert len(app.list_jobs(b, saved)) == 1 and repo.get_build(a.user_id, saved) is None
        done.set()
        return attempt

    totals = {"rounds": rounds, "import_retries": 0, "worker_retries": 0}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for i in range(1, rounds+1):
            job = submit(i, f"job-{i}")
            start = Barrier(3)
            done = Event()
            def call(number, action):
                start.wait(timeout=5)
                time.sleep(((number+i) % 3)*0.15)
                return action()
            tree_task = pool.submit(call, 0, tree)
            save_task = pool.submit(call, 1, lambda: save_copy(i, done))
            calc_task = pool.submit(call, 2, lambda: finish(job, done))
            tree_task.result()
            totals["import_retries"] += save_task.result()
            totals["worker_retries"] += calc_task.result()-1
            assert len(app.list_builds(b)) == i and len(app.list_builds(a)) == 1
            assert budget.poe2_status()["turnAttemptsUsed"] == i+1
            print("round", i, json.dumps(timings.report()), flush=True)
    assert budget.poe2_status()["candidatesUsed"] == rounds+1
    assert len(app.list_jobs(a, build.id)) == rounds+3
    if not legacy:
        assert totals["import_retries"] == 0
    print("summary", json.dumps({**totals, **timings.report(), "completed_requests": rounds*3,
                                  "import_response_p95_ms": sorted(receipts)[math.ceil(len(receipts)*0.95)-1],
                                  "history_p95_ms": sorted(history_ms)[math.ceil(len(history_ms)*0.95)-1],
                                  "duplicate_builds": len(app.list_builds(b))-rounds,
                                  "research_charges_including_forced": budget.poe2_status()["turnAttemptsUsed"]}))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions to run the workload")
    with tempfile.TemporaryDirectory(prefix="p1-mixed-") as work:
        os.environ["POE2_ENGINE_LOCK"] = str(Path(work)/"engine.lock")
        run()
