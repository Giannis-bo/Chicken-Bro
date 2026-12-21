"""Publish private queue measurements without mistaking a sampler for a consumer."""
import logging
import time
from threading import Lock

LOG = logging.getLogger(__name__)

# Each query only looks at active jobs. Timestamps and counts stay in the
# environment's private heartbeat file. No per-user identifiers are selected.
_QUEUES = {
    "simc": ("""ops.job_queue q LEFT JOIN simc.simulation_attempts a
                ON a.job_id=q.id AND a.attempt_number=q.attempt""",
             "q.status = 'queued'", "q.available_at", "COALESCE(a.started_at,q.available_at)",
             "q.domain = 'simc' AND q.status IN ('queued','running')"),
    "chat": ("chat.executions", "stage = 'pending'", "created_at", "execution_started_at",
             "stage IN ('pending','running')"),
    "poe2": ("""(SELECT status,created_at,lease_expires_at FROM poe2.jobs
                  UNION ALL SELECT status,created_at,lease_expires_at FROM poe2.build_import_requests) AS engine""",
             "status = 'queued'", "created_at", "lease_expires_at - interval '60 seconds'",
             "status IN ('queued','running')"),
    "poe2_import": ("poe2.character_imports", "status = 'queued'", "updated_at",
                    "lease_expires_at - interval '600 seconds'",
                    "status IN ('queued','fetching','mapping','validating')"),
}


class WorkerLaneMonitor:
    def __init__(self, connect, writer, *, durable, clock=time.time):
        self.connect = connect
        self.writer = writer
        self.clock = clock
        self.lock = Lock()
        self.polls = {lane: (0, 0) for lane in _QUEUES if lane != "chat" or durable}

    def polled(self, lane):
        with self.lock:
            now = int(self.clock())
            self.polls[lane] = (now, now)

    def progress(self, lane):
        with self.lock:
            self.polls[lane] = (self.polls[lane][0], int(self.clock()))

    def publish(self):
        with self.lock:
            polls = self.polls.copy()
        lanes = {}
        with self.connect() as db:
            db.execute("SET TRANSACTION READ ONLY")
            db.execute("SET LOCAL statement_timeout = '1500ms'")
            for lane, (last_poll, last_progress) in polls.items():
                table, pending, since, started, active = _QUEUES[lane]
                sample = {"lastPollAt": last_poll, "lastProgressAt": last_progress}
                lanes[lane] = sample
                try:
                    # A failed or missing queue must not suppress other lanes.
                    with db.transaction():
                        queued, oldest, running, age, expired = db.execute(f"""
                            SELECT count(*) FILTER (WHERE {pending}),
                                   GREATEST(0, floor(extract(epoch FROM
                                       now() - (min({since}) FILTER (WHERE {pending})))))::bigint,
                                   count(*) FILTER (WHERE NOT ({pending})),
                                   GREATEST(0, floor(extract(epoch FROM
                                       now() - (min({started}) FILTER (WHERE NOT ({pending}))))))::bigint,
                                   count(*) FILTER (WHERE NOT ({pending}) AND
                                       (lease_expires_at IS NULL OR lease_expires_at <= now()))
                            FROM {table} WHERE {active}
                        """).fetchone()
                    sample.update(queued=queued, oldestPendingSeconds=oldest,
                                  inFlight=running, oldestInFlightSeconds=age, expiredLeases=expired)
                except Exception as error:
                    LOG.warning("worker_metrics_failed lane=%s exception_type=%s", lane, type(error).__name__)
        self.writer.write(lanes=lanes)

    def run(self, stop):
        while not stop.is_set():
            try:
                self.publish()
            except Exception as error:
                # No fabricated healthy heartbeat if sampling or file I/O fails.
                LOG.error("worker_heartbeat_failed exception_type=%s", type(error).__name__)
            stop.wait(5)
