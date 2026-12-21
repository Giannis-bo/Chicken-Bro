import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from server.app.poe2.domain import BuildImport, Poe2Build, Poe2Job, Poe2JobStatus


def _v(row: Any, key: str, index: int):
    return row[key] if isinstance(row, Mapping) else row[index]


def _json(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class IdempotencyConflict(Exception):
    pass


class ImportPending(Exception):
    pass


class InvalidJobCursor(ValueError):
    pass


@dataclass(frozen=True)
class ImportClaim:
    user_id: UUID
    key: str
    claim_id: UUID


@dataclass(frozen=True)
class QueuedImport(ImportClaim):
    attempt: int
    payload: Mapping


def _retry_delay(code: str, attempt: int) -> timedelta | None:
    seconds = {1: 2, 2: 5}.get(attempt) if code == 'POE2_ENGINE_BUSY' else None
    return timedelta(seconds=seconds) if seconds else None


class LeaseLost(Exception):
    pass


class PostgresPoe2Repository:
    def __init__(self, connection_factory: Callable[[], Any]):
        self._connect = connection_factory

    @staticmethod
    def _import(row):
        return BuildImport(_v(row, 'id', 0), Poe2JobStatus(_v(row, 'status', 1)),
                           _v(row, 'build_id', 2), _v(row, 'public_error_code', 3))

    def enqueue_build_import(self, user_id: UUID, key: str, fingerprint: str, payload: Mapping) -> BuildImport:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("""INSERT INTO poe2.build_import_requests
                (user_id,request_key,request_hash,status,payload) VALUES (%s,%s,%s,'queued',%s::jsonb)
                ON CONFLICT (user_id,request_key) DO NOTHING""", (user_id, key, fingerprint, _json(payload)))
            cur.execute("""SELECT id,status,build_id,public_error_code,request_hash
                FROM poe2.build_import_requests WHERE user_id=%s AND request_key=%s""", (user_id, key))
            row = cur.fetchone()
            if _v(row, 'request_hash', 4) != fingerprint:
                raise IdempotencyConflict()
            return self._import(row)

    def get_build_import(self, user_id: UUID, request_id: UUID) -> BuildImport | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("""SELECT id,status,build_id,public_error_code FROM poe2.build_import_requests
                WHERE user_id=%s AND id=%s AND status<>'reserved'""", (user_id, request_id))
            row = cur.fetchone()
            return self._import(row) if row else None

    def pending_build_import(self, user_id: UUID) -> BuildImport | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("""SELECT id,status,build_id,public_error_code FROM poe2.build_import_requests
                WHERE user_id=%s AND status IN ('queued','running')
                ORDER BY created_at DESC,id DESC LIMIT 1""", (user_id,))
            row = cur.fetchone()
            return self._import(row) if row else None

    def claim_build_import(self) -> QueuedImport | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("""UPDATE poe2.build_import_requests SET status='failed',payload=NULL,
                public_error_code='POE2_ATTEMPTS_EXHAUSTED',claim_id=NULL,lease_expires_at=NULL
                WHERE status='running' AND lease_expires_at<=now() AND attempt_count>=3""")
            cur.execute("""WITH candidate AS (
                    SELECT id FROM poe2.build_import_requests WHERE attempt_count<3 AND (
                        (status='queued' AND (retry_at IS NULL OR retry_at<=now()))
                        OR (status='running' AND lease_expires_at<=now()))
                    ORDER BY created_at,id FOR UPDATE SKIP LOCKED LIMIT 1
                ) UPDATE poe2.build_import_requests i SET status='running',claim_id=%s,
                    lease_expires_at=clock_timestamp()+interval '60 seconds',
                    attempt_count=attempt_count+1,retry_at=NULL
                FROM candidate c WHERE i.id=c.id
                RETURNING user_id,request_key,claim_id,attempt_count,payload""", (uuid4(),))
            row = cur.fetchone()
            if row is None:
                return None
            return QueuedImport(_v(row, 'user_id', 0), _v(row, 'request_key', 1), _v(row, 'claim_id', 2),
                                _v(row, 'attempt_count', 3), _v(row, 'payload', 4))

    @staticmethod
    def _lock_import(cur, claim: ImportClaim):
        cur.execute("""SELECT claim_id FROM poe2.build_import_requests
            WHERE user_id=%s AND request_key=%s AND claim_id=%s FOR UPDATE""",
            (claim.user_id, claim.key, claim.claim_id))
        if cur.fetchone() is None:
            raise LeaseLost()

    def fail_build_import(self, claim: QueuedImport, code: str) -> None:
        delay = _retry_delay(code, claim.attempt)
        with self._connect() as conn, conn.cursor() as cur:
            self._lock_import(cur, claim)
            cur.execute("""UPDATE poe2.build_import_requests SET status=%s,claim_id=NULL,
                lease_expires_at=NULL,public_error_code=%s,retry_at=statement_timestamp()+%s::interval,
                payload=CASE WHEN %s THEN payload ELSE NULL END
                WHERE user_id=%s AND request_key=%s AND claim_id=%s AND status='running'
                AND lease_expires_at>clock_timestamp() RETURNING id""",
                ('queued' if delay else 'failed', '' if delay else code, delay, bool(delay),
                 claim.user_id, claim.key, claim.claim_id))
            if cur.fetchone() is None:
                raise LeaseLost()

    def reserve_import(self, claim: ImportClaim, request_hash: str) -> UUID | None:
        """Return an existing build, or reserve this key without holding a DB connection during PoB."""
        key = (claim.user_id, claim.key)
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("""INSERT INTO poe2.build_import_requests (user_id,request_key,request_hash)
                VALUES (%s,%s,%s) ON CONFLICT (user_id,request_key) DO NOTHING""", (*key, request_hash))
            cur.execute("""SELECT request_hash,build_id FROM poe2.build_import_requests
                WHERE user_id=%s AND request_key=%s FOR UPDATE""", key)
            row = cur.fetchone()
            if _v(row, 'request_hash', 0) != request_hash:
                raise IdempotencyConflict()
            existing = _v(row, 'build_id', 1)
            if existing is not None:
                return UUID(str(existing))
            cur.execute("""UPDATE poe2.build_import_requests SET claim_id=%s,
                lease_expires_at=clock_timestamp()+interval '90 seconds'
                WHERE user_id=%s AND request_key=%s
                  AND (claim_id IS NULL OR lease_expires_at<=clock_timestamp()) RETURNING claim_id""",
                (claim.claim_id, *key))
            if cur.fetchone() is None:
                raise ImportPending()
        return None

    def release_import(self, claim: ImportClaim) -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("""UPDATE poe2.build_import_requests SET claim_id=NULL,lease_expires_at=NULL
                WHERE user_id=%s AND request_key=%s AND claim_id=%s""",
                (claim.user_id, claim.key, claim.claim_id))

    def create_build(self, build: Poe2Build, *, baseline: Poe2Job | None = None,
                     claim: ImportClaim | None = None) -> Poe2Build:
        if claim is not None and (claim.user_id != build.user_id or baseline is None):
            raise ValueError('POE2_IMPORT_BASELINE_INVALID')
        if baseline is not None and (baseline.build_id != build.id or baseline.user_id != build.user_id
                or baseline.status != Poe2JobStatus.SUCCEEDED or baseline.changes or baseline.result is None):
            raise ValueError('POE2_IMPORT_BASELINE_INVALID')
        with self._connect() as conn:
            with conn.cursor() as cur:
                if claim is not None:
                    self._lock_import(cur, claim)
                cur.execute("""INSERT INTO poe2.builds
                    (id,user_id,title,source_xml,game_version,league,input_sha256,engine_version,export_code,summary_json,created_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)""",
                    (build.id,build.user_id,build.title,build.source_xml,build.game_version,build.league,
                     build.input_sha256,build.engine_version,build.export_code,_json(build.summary),build.created_at))
                if baseline is not None:
                    cur.execute("""INSERT INTO poe2.jobs
                        (id,user_id,build_id,idempotency_key,request_hash,changes_json,status,result_json,
                         public_error_code,attempt_count,lease_owner,lease_expires_at,created_at,updated_at)
                        VALUES (%s,%s,%s,%s,%s,'{}'::jsonb,'succeeded',%s::jsonb,'',0,'',NULL,%s,%s)""",
                        (baseline.id,build.user_id,build.id,baseline.idempotency_key,baseline.request_hash,
                         _json(baseline.result),baseline.created_at,baseline.updated_at))
                if claim is not None:
                    cur.execute("""UPDATE poe2.build_import_requests
                        SET build_id=%s,claim_id=NULL,lease_expires_at=NULL,status='succeeded',payload=NULL
                        WHERE user_id=%s AND request_key=%s AND claim_id=%s
                          AND lease_expires_at>clock_timestamp() AND build_id IS NULL RETURNING build_id""",
                        (build.id, claim.user_id, claim.key, claim.claim_id))
                    if cur.fetchone() is None:
                        raise LeaseLost()
        return build

    def get_build(self, user_id: UUID, build_id: UUID) -> Poe2Build | None:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("""SELECT id,user_id,title,source_xml,game_version,league,input_sha256,
                    engine_version,export_code,summary_json,created_at FROM poe2.builds
                    WHERE user_id=%s AND id=%s AND deleted_at IS NULL""", (user_id,build_id))
                row=cur.fetchone()
        return self._build(row) if row else None

    def list_builds(self, user_id: UUID, limit: int = 50):
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("""SELECT id,user_id,title,source_xml,game_version,league,input_sha256,
                    engine_version,export_code,summary_json,created_at FROM poe2.builds
                    WHERE user_id=%s AND deleted_at IS NULL ORDER BY created_at DESC,id DESC LIMIT %s""",(user_id,min(max(limit,1),100)))
                rows=cur.fetchall()
        return [self._build(row) for row in rows]

    def delete_build(self, user_id: UUID, build_id: UUID) -> bool:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("""UPDATE poe2.builds SET deleted_at=COALESCE(deleted_at,now())
                    WHERE user_id=%s AND id=%s RETURNING id""", (user_id,build_id))
                return cur.fetchone() is not None

    def reusable_job(self, user_id, build_id, changes, engine_version):
        with self._connect() as conn, conn.cursor() as cur:
            return self._reusable_job(cur, user_id, build_id, changes, engine_version)

    def _reusable_job(self, cur, user_id, build_id, changes, engine_version, *,
                      reuse_pending=False, reuse_success=True):
        # Fetch lazily so one bad result cannot mask valid history or a live claim,
        # and a long history of matching exports need not be copied into memory.
        with cur.connection.cursor(name='reusable_' + uuid4().hex) as rows:
            rows.itersize = 2
            rows.execute("""SELECT id,user_id,build_id,idempotency_key,request_hash,changes_json,status,
            result_json,public_error_code,attempt_count,lease_owner,lease_expires_at,created_at,updated_at
            FROM poe2.jobs WHERE user_id=%s AND build_id=%s AND changes_json=%s::jsonb
            AND EXISTS (SELECT 1 FROM poe2.builds b
                WHERE b.id=poe2.jobs.build_id AND b.user_id=poe2.jobs.user_id AND b.deleted_at IS NULL
                  AND b.engine_version=%s AND (poe2.jobs.status <> 'succeeded'
                      OR b.input_sha256=poe2.jobs.result_json->>'inputSha256'))
            AND ((%s AND status='succeeded' AND result_json->>'engineVersion'=%s)
                OR (%s AND status IN ('queued','running')))
            ORDER BY (status='succeeded') DESC,created_at DESC,id DESC""",
            (user_id, build_id, _json(changes), engine_version, reuse_success, engine_version, reuse_pending))
            for row in rows:
                job = self._job(row)
                if not job.matches_recorded_hash(job.request_hash, engine_version):
                    # Before the shared fingerprint, a ready character import stored the XML digest.
                    # Require the owning import's exact baseline link as well as the build checks above.
                    if (job.status != Poe2JobStatus.SUCCEEDED or job.changes
                            or not isinstance(job.result, Mapping) or job.request_hash != job.result.get('inputSha256')
                            or not job.idempotency_key.startswith('character-import:')):
                        continue
                    cur.execute("""SELECT 1 FROM poe2.character_imports WHERE status='ready' AND user_id=%s
                        AND build_id=%s AND baseline_job_id=%s AND 'character-import:' || id::text = %s""",
                        (user_id, build_id, job.id, job.idempotency_key))
                    if cur.fetchone() is None:
                        continue
                if job.status == Poe2JobStatus.SUCCEEDED and (
                        not isinstance(job.result, Mapping) or
                        job.for_source(job.result.get('inputSha256'), engine_version).status != Poe2JobStatus.SUCCEEDED):
                    continue
                return job
        return None

    @staticmethod
    def previous_configs(cur, build: Poe2Build, changes: Mapping):
        if not any(type(value) is int for value in changes.get('config', {}).values()):
            return ()
        # Research is keyed by source, including copies. Compare JSONB by value
        # but return text to keep 80.0 distinct from 80 in historical keys.
        cur.execute("""SELECT DISTINCT (j.changes_json->'config')::text AS config
            FROM poe2.jobs j JOIN poe2.builds b ON b.id=j.build_id AND b.user_id=j.user_id
            WHERE j.user_id=%s AND b.input_sha256=%s AND b.engine_version=%s
              AND j.changes_json=%s::jsonb""",
            (build.user_id, build.input_sha256, build.engine_version, _json(changes)))
        return [json.loads(_v(row, 'config', 0)) for row in cur.fetchall()]

    def create_job(self, job: Poe2Job, *, engine_version: str, reuse_success: bool, admit) -> Poe2Job:
        with self._connect() as conn, conn.cursor() as cur:
            # Different keys for the same build serialize on the build. The same key on
            # two builds must not be bound to a new job and a replay in parallel.
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                        (f'poe2-job:{job.user_id}:{job.idempotency_key}',))
            cur.execute("""SELECT id FROM poe2.builds WHERE id=%s AND user_id=%s
                AND engine_version=%s AND deleted_at IS NULL FOR UPDATE""",
                (job.build_id, job.user_id, engine_version))
            if cur.fetchone() is None:
                raise KeyError('POE2_BUILD_NOT_FOUND')
            cur.execute("""SELECT j.id,j.user_id,j.build_id,j.idempotency_key,j.request_hash,j.changes_json,j.status,
                j.result_json,j.public_error_code,j.attempt_count,j.lease_owner,j.lease_expires_at,j.created_at,j.updated_at,
                COALESCE(r.request_hash,j.request_hash) AS bound_hash, j.changes_json=%s::jsonb AS same_changes
                FROM poe2.jobs j LEFT JOIN poe2.job_replays r
                    ON r.job_id=j.id AND r.user_id=j.user_id AND r.request_key=%s
                WHERE j.user_id=%s AND (j.idempotency_key=%s OR r.job_id IS NOT NULL)""",
                (_json(job.changes), job.idempotency_key, job.user_id, job.idempotency_key))
            row = cur.fetchone()
            if row is not None:
                if cur.fetchone() is not None:
                    raise IdempotencyConflict()
                original = self._job(row)
                bound = _v(row, 'bound_hash', 14)
                if (original.build_id != job.build_id or not _v(row, 'same_changes', 15)
                        or (bound != job.request_hash and not original.matches_recorded_hash(bound, engine_version))):
                    raise IdempotencyConflict()
                return original
            reused = self._reusable_job(cur, job.user_id, job.build_id, job.changes, engine_version,
                                        reuse_pending=True, reuse_success=reuse_success)
            if reused is not None:
                cur.execute("""INSERT INTO poe2.job_replays(user_id,request_key,job_id,request_hash)
                    VALUES (%s,%s,%s,%s)""", (job.user_id, job.idempotency_key, reused.id, job.request_hash))
                return reused
            # Only a new Chat execution can reserve research budget, in this same transaction.
            admit(cur)
            cur.execute("""INSERT INTO poe2.jobs
                (id,user_id,build_id,idempotency_key,request_hash,changes_json,status,created_at,updated_at)
                VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s)""",
                (job.id, job.user_id, job.build_id, job.idempotency_key, job.request_hash, _json(job.changes),
                 job.status.value, job.created_at, job.updated_at))
        return job

    def get_job(self, user_id: UUID, job_id: UUID) -> Poe2Job | None:
        jobs = self._owner_jobs(user_id, job_id=job_id, limit=1)
        return jobs[0] if jobs else None

    def get_job_internal(self, job_id: UUID) -> Poe2Job | None:
        return self._get_job("id=%s",(job_id,))

    def _get_job(self, where, params):
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("""SELECT id,user_id,build_id,idempotency_key,request_hash,changes_json,status,
                    result_json,public_error_code,attempt_count,lease_owner,lease_expires_at,created_at,updated_at
                    FROM poe2.jobs WHERE """+where,params)
                row=cur.fetchone()
        return self._job(row) if row else None

    def list_jobs(self, user_id: UUID, build_id: UUID | None = None, limit: int = 50):
        return self._owner_jobs(user_id, build_id=build_id, limit=limit)

    def job_page(self, user_id, build_id, limit, cursor):
        return self._owner_jobs(user_id, build_id=build_id, limit=limit, cursor=cursor)

    def _owner_jobs(self, user_id, *, job_id=None, build_id=None, limit, cursor=None):
        with self._connect() as conn:
            with conn.cursor() as cur:
                query="""SELECT j.id,j.user_id,j.build_id,j.idempotency_key,j.request_hash,j.changes_json,j.status,
                    j.result_json,j.public_error_code,j.attempt_count,j.lease_owner,j.lease_expires_at,j.created_at,
                    j.updated_at,b.input_sha256,b.engine_version FROM poe2.jobs j
                    JOIN poe2.builds b ON b.id=j.build_id AND b.user_id=j.user_id
                    WHERE j.user_id=%s AND b.deleted_at IS NULL"""
                params=[user_id]
                if job_id is not None:
                    query += " AND j.id=%s"; params.append(job_id)
                if build_id is not None:
                    query += " AND j.build_id=%s"; params.append(build_id)
                if cursor is not None:
                    cur.execute("""SELECT j.created_at FROM poe2.jobs j JOIN poe2.builds b
                        ON b.id=j.build_id AND b.user_id=j.user_id
                        WHERE j.user_id=%s AND j.id=%s AND b.deleted_at IS NULL
                            AND (%s::uuid IS NULL OR j.build_id=%s)""", (user_id, cursor, build_id, build_id))
                    anchor = cur.fetchone()
                    if anchor is None:
                        raise InvalidJobCursor()
                    query += " AND (j.created_at,j.id)<(%s,%s)"
                    params.extend([_v(anchor, 'created_at', 0), cursor])
                query += " ORDER BY j.created_at DESC,j.id DESC LIMIT %s"; params.append(min(max(limit,1),101))
                cur.execute(query,tuple(params)); rows=cur.fetchall()
        return [self._job(row).for_source(_v(row,'input_sha256',14), _v(row,'engine_version',15)) for row in rows]

    def claim_next(self, worker_id: str, now: datetime | None = None, lease_seconds: int = 60) -> Poe2Job | None:
        now=now or datetime.now(timezone.utc); expires=now+timedelta(seconds=lease_seconds)
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("""UPDATE poe2.jobs SET status='failed',public_error_code='POE2_ATTEMPTS_EXHAUSTED',
                    lease_owner='',lease_expires_at=NULL,updated_at=%s
                    WHERE attempt_count >= 3 AND status IN ('queued','running')
                      AND (lease_expires_at IS NULL OR lease_expires_at <= %s)""",(now,now))
                cur.execute("""SELECT id FROM poe2.jobs
                    WHERE attempt_count < 3 AND (
                        (status='queued' AND (retry_at IS NULL OR retry_at <= %s))
                        OR (status='running' AND lease_expires_at <= %s))
                    ORDER BY created_at,id FOR UPDATE SKIP LOCKED LIMIT 1""",(now,now))
                row=cur.fetchone()
                if not row:return None
                job_id=_v(row,'id',0)
                cur.execute("""UPDATE poe2.jobs SET status='running',attempt_count=attempt_count+1,
                    lease_owner=%s,lease_expires_at=%s,updated_at=%s,retry_at=NULL WHERE id=%s
                    RETURNING id,user_id,build_id,idempotency_key,request_hash,changes_json,status,result_json,
                    public_error_code,attempt_count,lease_owner,lease_expires_at,created_at,updated_at""",
                    (worker_id,expires,now,job_id)); claimed=cur.fetchone()
        return self._job(claimed)

    def complete(self, job_id: UUID, worker_id: str, result: Mapping, *, attempt: int):
        self._finish(job_id, worker_id, attempt, 'succeeded', result, '')

    def fail(self, job_id: UUID, worker_id: str, error_code: str, *, attempt: int):
        delay = _retry_delay(error_code, attempt)
        self._finish(job_id, worker_id, attempt, 'queued' if delay else 'failed',
                     None, '' if delay else error_code, delay)

    def _finish(self, job_id, worker_id, attempt, status, result, error_code, delay=None):
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("""SELECT id FROM poe2.jobs WHERE id=%s AND status='running'
                AND lease_owner=%s AND attempt_count=%s FOR UPDATE""", (job_id, worker_id, attempt))
            if cur.fetchone() is None:
                raise LeaseLost()
            cur.execute("""UPDATE poe2.jobs SET status=%s,result_json=%s::jsonb,public_error_code=%s,
                lease_owner='',lease_expires_at=NULL,updated_at=statement_timestamp(),
                retry_at=statement_timestamp()+%s::interval
                WHERE id=%s AND lease_expires_at>clock_timestamp() RETURNING id""",
                (status, _json(result) if result is not None else None, error_code,
                 delay, job_id))
            if cur.fetchone() is None:
                raise LeaseLost()

    @staticmethod
    def _build(r):
        summary=_v(r,'summary_json',9); summary=json.loads(summary) if isinstance(summary,str) else summary
        return Poe2Build(UUID(str(_v(r,'id',0))),UUID(str(_v(r,'user_id',1))),_v(r,'title',2),_v(r,'source_xml',3),
            _v(r,'game_version',4),_v(r,'league',5),_v(r,'input_sha256',6),_v(r,'engine_version',7),
            _v(r,'export_code',8),summary,_v(r,'created_at',10))

    @staticmethod
    def _job(r):
        changes=_v(r,'changes_json',5); result=_v(r,'result_json',7)
        if isinstance(changes,str):changes=json.loads(changes)
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except ValueError:
                result = None
        return Poe2Job(UUID(str(_v(r,'id',0))),UUID(str(_v(r,'user_id',1))),UUID(str(_v(r,'build_id',2))),
            _v(r,'idempotency_key',3),_v(r,'request_hash',4),changes,Poe2JobStatus(_v(r,'status',6)),result,
            _v(r,'public_error_code',8),int(_v(r,'attempt_count',9)),_v(r,'lease_owner',10),
            _v(r,'lease_expires_at',11),_v(r,'created_at',12),_v(r,'updated_at',13))
