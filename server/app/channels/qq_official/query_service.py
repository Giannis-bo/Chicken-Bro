"""Bounded network reads leave the QQ websocket thread free for heartbeats."""
from concurrent.futures import ThreadPoolExecutor
import logging
import time
from .guidance import QUERY_WORKERS, REPLY_SECONDS, fallback_packet
from .query_commands import QueryRequest, format_result

LOG = logging.getLogger(__name__)


class QueryService:
    def __init__(self, repository, source, *, battle_source=None, battle_writer=None, guidance_writer=None):
        self.repository, self.source = repository, source
        self.battle_source = battle_source
        self.battle_writer = battle_writer
        self.guidance_writer = guidance_writer
        self.pool = ThreadPoolExecutor(max_workers=QUERY_WORKERS, thread_name_prefix='qq-character-query')
        self.active = {}
        self._clock = time.monotonic

    @staticmethod
    def _late(packet):
        status = 'ready' if packet.get('status') == 'ready' else 'fallback'
        seconds = packet.get('seconds')
        elapsed = seconds if type(seconds) in (int, float) else -1
        LOG.info('official_qq_guidance_late outcome=%s model_seconds=%.2f', status, elapsed)

    def advance(self):
        for future, job in list(self.active.items()):
            if (job is not None and 'reply_by' in job and not future.done()
                    and self._clock() >= job['reply_by']):
                # Retain the bounded worker slot until its one invocation ends.
                # Never publish the late result or keep a second delivery lease.
                packet = fallback_packet('reply_deadline', job['request']['message'])
                packet.update(modelCalls=None, seconds=REPLY_SECONDS)
                self.repository.finish_query(job, packet['text'], packet=packet)
                self.active[future] = job = None
            if not future.done():
                continue
            if job is None:
                if future.cancelled() or future.exception() is not None:
                    LOG.info('official_qq_guidance_late outcome=error')
                del self.active[future]
                continue
            packet = None
            try:
                packet = future.result()
                if job['request']['kind'] == 'guidance':
                    text = packet['text']; failed = False
                elif job['request']['kind'].startswith('battle_'):
                    from .battle_commands import format_battle
                    text = format_battle(packet, job['request']['kind'])
                    failed = packet.get('status') == 'unavailable'
                else:
                    from .query_status import character_status
                    text = format_result(packet)
                    packet = character_status(packet)
                    failed = packet['status'] == 'unavailable'
            except Exception:
                if job['request']['kind'] == 'guidance':
                    packet = fallback_packet('unavailable', job['request']['message'])
                    text = packet['text']; failed = False
                else:
                    text = '数据查询失败，请稍后重新发送查询命令。'; failed=True; packet=None
            self.repository.finish_query(job,text,failed=failed,packet=packet)
            del self.active[future]
        while True:
            # A late model holds a real worker after its DB job is done. Only
            # take guidance for immediate local delivery when no slot is free.
            saturated = len(self.active) >= QUERY_WORKERS
            job = self.repository.claim_query(guidance_only=saturated)
            if not job: break
            if job['request']['kind'] == 'guidance':
                remaining = REPLY_SECONDS - job.get('queued_seconds', 0)
                if saturated or remaining <= 0:
                    reason = 'queue_deadline' if remaining <= 0 else 'busy'
                    packet = fallback_packet(reason, job['request']['message'])
                    self.repository.finish_query(job, packet['text'], packet=packet)
                    continue
                job['reply_by'] = self._clock() + remaining
            future = self.pool.submit(self._query,job)
            self.active[future] = job

    def _query(self,job):
        if job['request']['kind'] == 'guidance':
            message = job['request']['message']
            if self.guidance_writer is None:
                return fallback_packet('unavailable', message)
            if self._clock() >= job['reply_by']:
                return fallback_packet('queue_deadline', message)
            result = self.guidance_writer.reply(message)
            # If the gateway was between polls, use actual completion time.
            if self._clock() < job['reply_by']:
                return result
            self._late(result)
            packet = fallback_packet('reply_deadline', message)
            packet.update(modelCalls=result.get('modelCalls'), seconds=REPLY_SECONDS)
            return packet
        if job['request']['kind'].startswith('battle_'):
            from .battle_commands import BattleRequest
            from .battle_source import BattleSource
            source = self.battle_source or BattleSource()
            start=time.monotonic()
            packet=source.query(BattleRequest(**job['request']),context=job.get('battle_context'))
            if self.battle_writer is not None:
                packet=self.battle_writer.apply(packet,timeout_seconds=max(0,min(60,140-(time.monotonic()-start))))
            return packet
        return self.source.query(QueryRequest(**job['request']))

    def close(self):
        self.pool.shutdown(wait=False,cancel_futures=True)
