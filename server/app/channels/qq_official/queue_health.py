"""Read-only companion to the official gateway, which owns dispatch and delivery."""
import logging
import time

from server.app.platform.postgres import PostgresConnectionFactory
from server.app.platform.worker_heartbeat import WorkerHeartbeatWriter


def pending_counts(connection):
    return connection.execute("""SELECT
        (SELECT count(*) FROM qq_channel.inbox WHERE state IN ('pending', 'running')),
        (SELECT count(*) FROM qq_channel.outbox WHERE state IN ('pending', 'sending')),
        (SELECT count(*) FROM qq_channel.official_queries WHERE completed_at IS NULL)
    """).fetchone()


def monitor(settings, worker_id, *, once=False):
    if settings.worker_scope != 'qq_official':
        raise ValueError('official monitor requires isolated scope')
    connect = PostgresConnectionFactory(settings).connection
    heartbeat = WorkerHeartbeatWriter(path=settings.worker_heartbeat_path,
                                       environment=settings.environment, worker_id=worker_id)
    previous = None
    while True:
        with connect() as db:
            pending = pending_counts(db)
        if pending != previous:
            logging.getLogger(__name__).info('official queues inbox=%d outbox=%d queries=%d', *pending)
            previous = pending
        heartbeat.write()
        if once:
            return 0
        time.sleep(min(10, settings.worker_heartbeat_ttl_seconds / 3))
