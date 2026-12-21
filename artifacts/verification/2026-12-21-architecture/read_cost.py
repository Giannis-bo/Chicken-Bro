"""Cloud-only timing sample. Supply one fresh socket-only p2_cost_* database."""
import json
import os
from math import ceil
from statistics import median
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

import psycopg

from server.app.chickenbro.durable import PostgresChatExecutions
from server.app.chickenbro.worker import ChatWorker
from server.app.identity.domain import Principal
from server.app.simulation.application import SimulationApplication
from server.app.simulation.repository import PostgresSimulationRepository
from tests.app_chat_durable_postgres_test import DurableChatPostgresTest
from tests.app_chickenbro_application_test import FakeCodex
from tests.app_simc_recovery_postgres_test import SimcRecoveryPostgresTest


def p95(samples):
    return round(sorted(samples)[ceil(len(samples)*.95)-1]*1000, 2)


def history(dsn):
    fixture = SimcRecoveryPostgresTest()
    fixture.setUp()
    assert fixture.worker.run_once()
    owner = Principal(fixture.job.user_id, 'web_cookie')
    with psycopg.connect(dsn) as db:
        db.execute("""INSERT INTO simc.simulation_jobs (id,user_id,snapshot_id,scenario_hash,compiler_revision,
            runtime_revision,idempotency_key,status,created_at,updated_at)
            SELECT gen_random_uuid(),user_id,snapshot_id,scenario_hash,compiler_revision,
                runtime_revision,'legacy-'||g,'failed',created_at,updated_at-interval '1 day'
            FROM simc.simulation_jobs CROSS JOIN generate_series(1,51) g WHERE id=%s""", (fixture.job.id,))
    counts = [0, 0]
    opening = []

    class Meter(psycopg.Cursor):
        def execute(self, *args, **kwargs):
            counts[1] += 1
            return super().execute(*args, **kwargs)

    def connect():
        counts[0] += 1
        t = perf_counter()
        db = psycopg.connect(dsn, options='-c role=wow_app', cursor_factory=Meter)
        opening.append(perf_counter() - t)
        return db

    app = SimulationApplication(repository=PostgresSimulationRepository(connect), source_router=None,
                                compiler=None, readiness_validator=None, runtime_capabilities=None)
    for limit in (1, 20, 50):
        times = []
        for i in range(12):
            counts[:] = [0, 0]
            t = perf_counter()
            page = app.list_jobs(owner, limit=limit)
            times.append(perf_counter()-t)
            assert len(page.items) == limit and page.items[0].result.primary_metric_value > 0
            assert all(x.scenario is None for x in page.items[1:])
        print('history', json.dumps(dict(limit=limit, connections=counts[0], statements=counts[1],
            median_ms=round(median(times)*1000, 2), p95_ms=p95(times))), flush=True)
    tail = app.list_jobs(owner, page.next_cursor, 50)
    assert len({x.job.id for x in (*page.items, *tail.items)}) == 52 and tail.next_cursor is None
    assert not app.list_jobs(Principal(uuid4(), 'web_cookie')).items
    print('connection_open_p95_ms', p95(opening), flush=True)
    fixture.doCleanups()


def chat():
    from inspect import signature
    fixture = DurableChatPostgresTest()
    fixture.setUp()
    run = fixture.admit()
    pieces = [f'{i:03}中文🙂' * 10 for i in range(100)]
    events = [{'type':'delta', 'text':chunk} for chunk in pieces] + [{'type':'completed'}]
    worker = ChatWorker(fixture.connect, FakeCodex(events))
    executions = PostgresChatExecutions(fixture.connect)
    original = PostgresChatExecutions.append_draft
    writes = []
    reads = [0, 0]
    offset = [0, 0]
    times = []
    can_slice = 'draft_offset' in signature(executions.snapshot).parameters

    def read(index):
        kw = {'draft_offset': offset[index]} if can_slice else {}
        row = executions.snapshot(fixture.owner, run, **kw)
        reads[index] += len(row['draft'].encode())
        offset[index] = len(row['draft']) + (offset[index] if can_slice else 0)
        return row

    def append(self, run_id, token, text):
        original(self, run_id, token, text)
        if not writes:
            times.append(perf_counter()-started)
        writes.append(text)
        read(0)
        read(1)

    started = perf_counter()
    with patch.object(PostgresChatExecutions, 'append_draft', append):
        assert worker.run_once()
    final = read(0)
    read(1)
    assert final['status'] == 'succeeded' and final['answer'] == ''.join(pieces) == ''.join(writes)
    assert executions.snapshot(fixture.owner, run)['draft'] == final['answer']
    print('chat', json.dumps(dict(fragments=len(pieces), draft_writes=len(writes),
          bytes_per_subscriber=reads[0], first_write_ms=round(times[0]*1000, 2), subscribers=2)))
    fixture.tearDown()


if __name__ == '__main__':
    dsn = os.environ['WOW_PG_TEST_DSN_V2']
    with psycopg.connect(dsn) as db:
        if not __debug__ or not db.execute("""SELECT inet_server_addr() IS NULL
            AND current_database() LIKE 'p2_cost_%' AND to_regnamespace('identity') IS NULL""").fetchone()[0]:
            raise RuntimeError('fresh isolated p2_cost_* database required')
    history(dsn)
    chat()
