"""Cloud-only SimC recovery check with a recorded source and the managed engine."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import psycopg

from server.app.platform.config import AppSettings
from server.app.simulation.compiler import scenario_hash
from server.app.simulation.domain import SimulationJob, SimulationJobStatus
from server.app.simulation.readiness import SimcRuntimeCapabilities, SimcReadinessValidator
from server.app.simulation.repository import PostgresSimulationRepository
from server.app.simulation.sources import WclCharacterAdapter, parse_character_source_url
from server.app.worker.main import build_worker
from server.migrations.product.apply import apply_product_migrations
from tests.app_simulation_sources_test import SimulationSourcesTest


def main():
    dsn = os.environ["P1_SIMC_DATABASE"]
    owner, other = uuid4(), uuid4()
    with psycopg.connect(dsn, autocommit=True) as db:
        if not db.execute("""SELECT inet_server_addr() IS NULL AND current_database() LIKE 'p1_simc_%'
                             AND to_regnamespace('identity') IS NULL""").fetchone()[0]:
            raise RuntimeError("a fresh socket-only p1_simc_* database is required")
        apply_product_migrations(db, Path("server/migrations/product"))
        db.execute("INSERT INTO identity.users(id) VALUES (%s),(%s)", (owner, other))
    capabilities = SimcRuntimeCapabilities.from_env()
    assert capabilities.runtime_revision and capabilities.compiler_revision == "chickenbro-simc-compiler-v7"
    gateway, enricher, *_ = SimulationSourcesTest()._giannis_gateway()
    candidate = WclCharacterAdapter(gateway, access_token="fixture", official_enricher=enricher).resolve(
        parse_character_source_url("https://cn.warcraftlogs.com/reports/CPGWvnJ2t9QMRrA1#fight=1&source=4"))
    report = SimcReadinessValidator().validate(candidate, capabilities)
    assert report.ready, report.blockers

    def connect():
        conn = psycopg.connect(dsn)
        conn.execute("SET ROLE wow_app")
        return conn

    repo = PostgresSimulationRepository(connect)
    snapshot = repo.save_snapshot_with_next_revision(candidate.to_source_snapshot(
        user_id=owner, snapshot_id=uuid4(), readiness_report=report))
    settings = AppSettings(environment="test", database_url=dsn,
                           worker_heartbeat_path=str(Path(os.environ["P1"]) / "work" / "simc-heartbeat"))
    worker = build_worker(worker_id="simc-recovery", lease_seconds=30, settings=settings, monitor_lanes=True)

    def submit(targets):
        scenario = {"fightStyle": "Patchwerk", "desiredTargets": targets, "iterations": 100, "maxTime": 60}
        now = datetime.now(timezone.utc)
        job = SimulationJob(id=uuid4(), user_id=owner, snapshot_id=snapshot.id, scenario_hash=scenario_hash(scenario),
            compiler_revision=capabilities.compiler_revision, runtime_revision=capabilities.runtime_revision,
            idempotency_key=str(uuid4()), status=SimulationJobStatus.QUEUED, public_error_code="", created_at=now, updated_at=now)
        repo.create_job_and_enqueue(job, payload={"snapshotId": str(snapshot.id), "scenario": scenario,
            "scenarioHash": job.scenario_hash, "compilerRevision": job.compiler_revision,
            "runtimeRevision": job.runtime_revision})
        return job

    metrics = []
    for targets in (1, 3):
        job = submit(targets)
        assert worker.run_once()
        saved = repo.get_job(owner, job.id)
        assert saved.status is SimulationJobStatus.SUCCEEDED, saved.public_error_code
        result = repo.get_result(owner, job.id)
        assert result.primary_metric_value > 0 and result.provenance["scenarioHash"] == job.scenario_hash
        assert result.runtime_revision == capabilities.runtime_revision
        assert result.provenance["snapshotId"] == str(snapshot.id)
        assert repo.get_result(other, job.id) is None and repo.get_job(other, job.id) is None
        metrics.append({"targets": targets, "metric": result.primary_metric_name,
                        "value": float(result.primary_metric_value), "profile": result.profile_sha256})
    assert metrics[0]["profile"] != metrics[1]["profile"] and metrics[0]["value"] != metrics[1]["value"]
    broken = submit(2)
    insert = PostgresSimulationRepository._insert_result
    generated = []

    def rollback(cursor, result):
        insert(cursor, result)
        generated.append(result.primary_metric_value)
        cursor.execute("SELECT 1/0")

    with patch.object(PostgresSimulationRepository, "_insert_result", staticmethod(rollback)):
        for _ in range(3):
            assert worker.run_once()
    assert len(generated) == 3 and min(generated) > 0
    with connect() as db:
        state = db.execute("""SELECT q.status,j.status,j.public_error_code,q.attempt,
            (SELECT count(*) FROM simc.simulation_attempts WHERE job_id=j.id AND finished_at IS NULL),
            (SELECT count(*) FROM simc.simulation_results WHERE job_id=j.id)
            FROM ops.job_queue q JOIN simc.simulation_jobs j ON j.id=q.id WHERE j.id=%s""", (broken.id,)).fetchone()
        assert state == ("failed", "failed", "SIMC_PERSISTENCE_FAILED", 3, 0, 0), state
    assert not worker.run_once() and repo.reconcile_failed_jobs() == 0
    print(json.dumps({"runtime": capabilities.runtime_revision, "compiler": capabilities.compiler_revision,
                      "success": metrics, "rolled_back": len(generated), "final": state}))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions to run the recovery check")
    main()
