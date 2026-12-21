"""Read-only companion to the official gateway, which owns dispatch and delivery."""
import logging
import time

from server.app.platform.postgres import PostgresConnectionFactory
from server.app.platform.worker_heartbeat import WorkerHeartbeatWriter


# The provider reply window closes after 280 seconds. Publish aggregate
# measurements only, with no message text or provider identities.
REPLY_WINDOW_SECONDS = 280
QUEUES = ('qq_inbox','qq_outbox','qq_queries')


def backlog(connection):
    rows = connection.execute("""WITH pending(lane, started_at, inbox_id) AS (
        SELECT 'qq_inbox',received_at,id FROM qq_channel.inbox WHERE state IN ('pending','running')
        UNION ALL SELECT 'qq_outbox',created_at,inbox_id FROM qq_channel.outbox WHERE state IN ('pending','sending')
        UNION ALL SELECT 'qq_queries',i.received_at,q.inbox_id FROM qq_channel.official_queries q
           JOIN qq_channel.inbox i ON i.id=q.inbox_id WHERE q.completed_at IS NULL
    ) SELECT lane, count(*), greatest(0,floor(extract(epoch FROM now()-min(started_at))))::bigint,
             count(*) FILTER (WHERE m.occurred_at IS NULL OR m.occurred_at<now()-%s*interval '1 second')
      FROM pending p LEFT JOIN qq_channel.official_messages m ON m.inbox_id=p.inbox_id
      GROUP BY lane""", (REPLY_WINDOW_SECONDS,))
    result = {k:{'pending':0,'oldestSeconds':0,'overdue':0} for k in QUEUES}
    for key, count, age, overdue in rows:
        result[key] = {'pending':count,'oldestSeconds':age,'overdue':overdue}
    return result


def pending_counts(connection):
    lanes = backlog(connection)
    return tuple(lanes[k]['pending'] for k in QUEUES)


def monitor(settings, worker_id, *, once=False):
    if settings.worker_scope != 'qq_official':
        raise ValueError('official monitor requires isolated scope')
    connect = PostgresConnectionFactory(settings).connection
    heartbeat = WorkerHeartbeatWriter(path=settings.worker_heartbeat_path,
                                       environment=settings.environment, worker_id=worker_id)
    previous = None
    while True:
        with connect() as db:
            db.execute("SET TRANSACTION READ ONLY")
            db.execute("SET LOCAL statement_timeout='1500ms'")
            lanes = backlog(db)
        overdue = tuple(k for k in QUEUES if lanes[k]['overdue'])
        if overdue and overdue != previous:
            logging.getLogger(__name__).warning('official queues overdue: %s', ','.join(overdue))
        previous = overdue
        heartbeat.write(lanes=lanes)
        if once:
            return 0
        time.sleep(min(10, settings.worker_heartbeat_ttl_seconds / 3))
