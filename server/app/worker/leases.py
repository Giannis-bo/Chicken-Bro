import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID


class LostLeaseError(RuntimeError):
    """Raised when a worker no longer owns the job it tried to mutate."""


@dataclass(frozen=True)
class JobLease:
    id: UUID
    domain: str
    command_type: str
    aggregate_id: UUID | None
    payload: Mapping[str, object]
    attempt: int
    max_attempts: int


_ERROR_CODE = re.compile(r"[A-Z][A-Z0-9_]{2,63}\Z")


def enqueue_job(
    cursor: Any,
    *,
    job_id: UUID,
    domain: str,
    command_type: str,
    aggregate_id: UUID | None,
    payload: Mapping[str, object],
    max_attempts: int = 3,
) -> None:
    if not 1 <= max_attempts <= 10:
        raise ValueError("max_attempts must be between 1 and 10")
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    cursor.execute(
        """
        INSERT INTO ops.job_queue (
            id, domain, command_type, aggregate_id, payload_json,
            status, max_attempts
        ) VALUES (%s, %s, %s, %s, %s::jsonb, 'queued', %s)
        """,
        (job_id, domain, command_type, aggregate_id, payload_json, max_attempts),
    )


# The worker name may be reused after a restart. Lock this claim generation
# first, then check wall time after any lock wait (now() is transaction time).
_LOCK_CLAIM = """
    WITH locked_claim AS MATERIALIZED (
        SELECT id, lease_expires_at FROM ops.job_queue
        WHERE id = %s AND status = 'running' AND lease_owner = %s AND attempt = %s
        FOR UPDATE
    )
"""
_LIVE_CLAIM = "SELECT id FROM locked_claim WHERE lease_expires_at > clock_timestamp()"


def require_current_lease(cursor: Any, job_id: UUID, worker_id: str, attempt: int) -> datetime:
    cursor.execute(_LOCK_CLAIM + "SELECT lease_expires_at FROM locked_claim WHERE lease_expires_at > clock_timestamp()",
                   (job_id, worker_id, attempt))
    claim = cursor.fetchone()
    if claim is None:
        raise LostLeaseError("job lease is no longer owned by this worker")
    return _row_value(claim, "lease_expires_at", 0)


_CLAIM_SQL = """
WITH candidate AS (
    SELECT id
    FROM ops.job_queue
    WHERE (
        status = 'queued' AND available_at <= now()
    ) OR (
        status = 'running' AND lease_expires_at < now()
    )
    ORDER BY available_at, created_at
    FOR UPDATE SKIP LOCKED
    LIMIT 1
)
UPDATE ops.job_queue AS jobs
SET status = 'running',
    attempt = jobs.attempt + 1,
    lease_owner = %s,
    lease_expires_at = now() + make_interval(secs => %s),
    heartbeat_at = now(),
    updated_at = now()
FROM candidate
WHERE jobs.id = candidate.id
RETURNING jobs.id, jobs.domain, jobs.command_type, jobs.aggregate_id,
          jobs.payload_json, jobs.attempt, jobs.max_attempts;
"""


class PostgresJobQueue:
    def __init__(self, connection_factory: Callable[[], Any], *,
                 on_terminal_failure: Callable[[Any, UUID], int] | None = None):
        self._connection_factory = connection_factory
        self._on_terminal_failure = on_terminal_failure

    def enqueue(
        self,
        *,
        job_id: UUID,
        domain: str,
        command_type: str,
        aggregate_id: UUID | None,
        payload: Mapping[str, object],
        max_attempts: int = 3,
    ) -> None:
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                enqueue_job(
                    cursor,
                    job_id=job_id,
                    domain=domain,
                    command_type=command_type,
                    aggregate_id=aggregate_id,
                    payload=payload,
                    max_attempts=max_attempts,
                )

    def claim(self, *, worker_id: str, lease_seconds: int) -> JobLease | None:
        if not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 1 and 3600")
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                cursor.execute(_CLAIM_SQL, (worker_id, lease_seconds))
                row = cursor.fetchone()
        if row is None:
            return None
        return self._lease_from_row(row)

    def heartbeat(self, job_id: UUID, *, worker_id: str, attempt: int, lease_seconds: int) -> None:
        if not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 1 and 3600")
        sql = """
            UPDATE ops.job_queue
            SET lease_expires_at = clock_timestamp() + make_interval(secs => %s),
                heartbeat_at = clock_timestamp(), updated_at = clock_timestamp()
        """
        self._lease_update(job_id, worker_id, attempt, sql, (lease_seconds,))

    def succeed(self, job_id: UUID, *, worker_id: str, attempt: int) -> None:
        sql = """
            UPDATE ops.job_queue
            SET status = 'succeeded', lease_owner = '',
                lease_expires_at = NULL, heartbeat_at = NULL,
                public_error_code = '', updated_at = now()
        """
        self._lease_update(job_id, worker_id, attempt, sql, ())

    def fail(self, job_id: UUID, *, worker_id: str, attempt: int, error_code: str, retryable: bool) -> None:
        if _ERROR_CODE.fullmatch(error_code) is None:
            raise ValueError("error_code must be a stable public literal")
        sql = """
            UPDATE ops.job_queue
            SET status = CASE
                    WHEN %s AND attempt < max_attempts THEN 'queued'
                    ELSE 'failed'
                END,
                available_at = CASE
                    WHEN %s AND attempt < max_attempts THEN now()
                    ELSE available_at
                END,
                lease_owner = '', lease_expires_at = NULL, heartbeat_at = NULL,
                public_error_code = %s, updated_at = now()
        """
        self._lease_update(job_id, worker_id, attempt, sql, (retryable, retryable, error_code))

    def _lease_update(self, job_id: UUID, worker_id: str, attempt: int, sql: str, params: tuple[object, ...]) -> None:
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                cursor.execute(_LOCK_CLAIM + sql + f""" WHERE id IN ({_LIVE_CLAIM})
                               RETURNING status, (SELECT lease_expires_at FROM locked_claim) AS deadline""",
                               (job_id, worker_id, attempt, *params))
                if cursor.rowcount != 1:
                    raise LostLeaseError("job lease is no longer owned by this worker")
                if self._on_terminal_failure is None:
                    return
                transition = cursor.fetchone()
                if _row_value(transition, "status", 0) == "failed":
                    self._on_terminal_failure(cursor, job_id)
                    # The queue update cleared the lease. Its locked, original
                    # deadline still fences a callback waiting on another row.
                    cursor.execute("SELECT clock_timestamp() < %s AS valid", (_row_value(transition, "deadline", 1),))
                    if not _row_value(cursor.fetchone(), "valid", 0):
                        raise LostLeaseError("job lease expired during terminal failure")

    @staticmethod
    def _lease_from_row(row: Any) -> JobLease:
        values = (
            _row_value(row, "id", 0),
            _row_value(row, "domain", 1),
            _row_value(row, "command_type", 2),
            _row_value(row, "aggregate_id", 3),
            _row_value(row, "payload_json", 4),
            _row_value(row, "attempt", 5),
            _row_value(row, "max_attempts", 6),
        )
        payload = values[4]
        if isinstance(payload, str):
            payload = json.loads(payload)
        if not isinstance(payload, Mapping):
            raise ValueError("job payload must be a JSON object")
        return JobLease(
            id=values[0] if isinstance(values[0], UUID) else UUID(str(values[0])),
            domain=str(values[1]),
            command_type=str(values[2]),
            aggregate_id=(
                values[3]
                if values[3] is None or isinstance(values[3], UUID)
                else UUID(str(values[3]))
            ),
            payload=dict(payload),
            attempt=int(values[5]),
            max_attempts=int(values[6]),
        )


def _row_value(row: Any, key: str, index: int) -> Any:
    if isinstance(row, Mapping):
        return row[key]
    return row[index]
