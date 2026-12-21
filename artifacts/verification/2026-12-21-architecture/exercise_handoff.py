"""Cloud-only SQL handoff checks. Requires a newly migrated isolated test database."""
import os
import re
from unittest.mock import patch
from uuid import uuid4

import psycopg

import deploy


def exercise():
    assert __debug__
    target = deploy.DB['candidate']
    with psycopg.connect(os.environ['WOW_PG_TEST_DSN_V2'], autocommit=True) as db:
        name, local = db.execute("SELECT current_database(),inet_server_addr() IS NULL").fetchone()
        deploy.require(local and re.fullmatch('p2_handoff_[0-9]+', name), 'isolated handoff database required')

        def query(scope, sql):
            deploy.require(scope == target and sql.startswith('SELECT '), 'wrong scope or statement')
            result = db.execute(sql).fetchone()[0]
            return ('t' if result else 'f') if isinstance(result, bool) else str(result)

        with db.transaction(force_rollback=True), patch.object(deploy, 'query', side_effect=query):
            assert deploy.handoff_safe(target)
            owner, imp, work = uuid4(), uuid4(), uuid4()
            db.execute("INSERT INTO identity.users(id) VALUES (%s)", (owner,))
            db.execute("""INSERT INTO poe2.build_import_requests
                (id,user_id,request_key,request_hash,status,payload)
                VALUES (%s,%s,'handoff',repeat('0',64),'queued',
                    '{"xml":"<fixture/>","title":"handoff","game_version":"","league":""}')""", (imp, owner))
            assert deploy.handoff_safe(target)
            db.execute("""UPDATE poe2.build_import_requests SET status='running',claim_id=gen_random_uuid(),
                lease_expires_at=now()+interval '1 minute' WHERE id=%s""", (imp,))
            assert not deploy.handoff_safe(target)
            db.execute("""UPDATE poe2.build_import_requests SET lease_expires_at=now()-interval '1 second'
                WHERE id=%s""", (imp,))
            assert deploy.handoff_safe(target)
            db.execute("""UPDATE poe2.build_import_requests SET payload='{}' WHERE id=%s""", (imp,))
            assert not deploy.handoff_safe(target)
            db.execute("""UPDATE poe2.build_import_requests SET status='failed',payload=NULL,
                claim_id=NULL,lease_expires_at=NULL WHERE id=%s""", (imp,))
            assert deploy.handoff_safe(target)
            snapshot = uuid4()
            db.execute("""INSERT INTO simc.source_snapshots(id,user_id,provider,source_url,source_key,
                revision,readiness,raw_sha256) VALUES (%s,%s,'raiderio','https://example.invalid/',
                'test',1,'READY_FOR_SIMC',repeat('0',64))""", (snapshot, owner))
            db.execute("""INSERT INTO simc.simulation_jobs(id,user_id,snapshot_id,scenario_hash,
                compiler_revision,runtime_revision,idempotency_key,status) VALUES
                (%s,%s,%s,repeat('1',64),'compiler','runtime','fixture','queued')""", (work, owner, snapshot))
            db.execute("""INSERT INTO ops.job_queue (id,domain,command_type,aggregate_id,status,payload_json)
                VALUES (%s,'simc','unknown',gen_random_uuid(),'queued',jsonb_build_object('snapshotId',%s::text,
                    'scenario','{}'::jsonb,'scenarioHash',repeat('1',64),'compilerRevision','compiler',
                    'runtimeRevision','runtime'))""", (work, snapshot))
            assert not deploy.handoff_safe(target)
            db.execute("UPDATE ops.job_queue SET command_type='run_simulation' WHERE id=%s", (work,))
            assert not deploy.handoff_safe(target)
            db.execute("UPDATE ops.job_queue SET aggregate_id=id WHERE id=%s", (work,))
            assert deploy.handoff_safe(target)
            db.execute("""UPDATE ops.job_queue SET payload_json=payload_json || '{"unknown":1}' WHERE id=%s""", (work,))
            assert not deploy.handoff_safe(target)
            db.execute("UPDATE ops.job_queue SET payload_json=payload_json-'unknown' WHERE id=%s", (work,))
            assert deploy.handoff_safe(target)
            db.execute("""UPDATE ops.job_queue SET status='running',lease_owner='fixture',
                         lease_expires_at=now()+interval '1 minute' WHERE id=%s""", (work,))
            assert not deploy.handoff_safe(target)
        assert db.execute('SELECT count(*) FROM identity.users WHERE id=%s', (owner,)).fetchone() == (0,)
        print('handoff SQL verified: pending, active, expired, unknown format, unknown command, SimC identity, payload; rolled back')


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('assertions required')
    exercise()
