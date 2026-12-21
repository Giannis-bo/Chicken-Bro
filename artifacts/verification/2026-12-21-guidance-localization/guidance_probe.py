"""Offline transport check. Never instantiate the QQ gateway or supply credentials for the QQ service."""
import json
import os
import sys
import time
from concurrent.futures import Future

sys.path.insert(0, os.getcwd())
from server.app.chickenbro.codex_adapter import _load_profile, _repair_profile
from server.app.channels.qq_official.guidance import DefaultGuidance

profile = os.environ['WOW_CODEX_PROFILE']
config = _repair_profile(_load_profile(profile))
assert config['model'] == 'gpt-6.3-astra' and config['model_reasoning_effort'] == 'xhigh'
assert all(not v.get('enabled', True) for v in config['mcp_servers'].values())
assert config['web_search'] == 'disabled' and not config['features']['shell_tool']
assert not any(k in os.environ for k in ('WOW_DATABASE_URL', 'PGPASSWORD', 'WOW_QQ_APP_KEY'))
assert os.path.realpath(os.environ['WOW_CODEX_BIN']).endswith('/0.179.0-x86_64-unknown-linux-musl/bin/codex')
from server.app.channels.qq_official.guidance import (
    command_hint, parse_reply, MODEL_SECONDS, REPLY_SECONDS, VERSION)
from server.app.channels.qq_official.query_service import QueryService

assert profile == 'chickenbro-official' and VERSION == 'bounded-model-guidance-v3'
assert MODEL_SECONDS == 20 and REPLY_SECONDS == 10


class MemoryQueue:
    def __init__(self, message):
        self.job = {'request': {'kind': 'guidance', 'message': message}}
        self.results = []

    def claim_query(self, *, guidance_only=False):
        if guidance_only and self.job:
            assert self.job['request']['kind'] == 'guidance'
        job, self.job = self.job, None
        return job

    def finish_query(self, job, text, *, packet, failed=False):
        assert not failed and text == packet['text'] and len(text) <= 80
        assert parse_reply(json.dumps({'reply': text})) == text
        self.results.append((time.monotonic(), packet))
        return True


class Trace:
    def __init__(self):
        self.writer = DefaultGuidance.configured()
        self.result = None
        self.calls = 0

    def reply(self, message):
        self.calls += 1
        self.result = self.writer.reply(message)
        return self.result


def dynamic(message, trace, category):
    queue = MemoryQueue(message)
    trace.result = None
    trace.calls = 0
    service = QueryService(queue, None, guidance_writer=trace)
    try:
        start = time.monotonic()
        service.advance()
        while service.active and time.monotonic() - start < MODEL_SECONDS + 5:
            time.sleep(.03)
            service.advance()
        assert not service.active and len(queue.results) == 1 and trace.calls == 1
        sent, packet = queue.results[0]
        result = trace.result
        assert result and result['modelCalls'] in (0, 1)
        assert sent - start <= REPLY_SECONDS + .5
        if packet['source'] == 'model':
            assert result == packet and result['modelCalls'] == 1
        else:
            assert packet['source'] == 'fallback'
        if category == 'chat':
            assert '聊' in packet['text'] and '/帮助' not in packet['text']
        if category == 'capabilities':
            assert any(word in packet['text'] for word in ('日志', '成绩', '战斗', '角色', '查', '复盘'))
        if category == 'mplus':
            assert any(word in packet['text'] for word in ('大米', '钥匙', '大秘境', '成绩', '查'))
        return {'case': category, 'delivered': packet['source'], 'replySeconds': round(sent-start, 3),
                'calls': result['modelCalls'], 'modelResult': result['status'],
                'modelSeconds': result.get('seconds'), 'reason': packet.get('errorCode'),
                'modelError': result.get('errorCode'), 'outputs': len(queue.results)}
    finally:
        service.close()


def saturated(trace):
    queue = MemoryQueue('我想看看朋友打钥匙的表现，有什么办法？')
    service = QueryService(queue, None, guidance_writer=trace)
    battle, late = Future(), Future()
    service.active.update({battle: {'request': {'kind': 'battle_summary'}}, late: None})
    try:
        service.advance()
        assert len(queue.results) == 1 and trace.calls == 0
        late.set_result({'status': 'ready', 'text': '迟到结果'})
        service.advance()
        assert len(queue.results) == 1 and set(service.active) == {battle}
        packet = queue.results[0][1]
        assert packet['errorCode'] == 'busy' and '/角色大米查询' in packet['text']
        return {'outputs': len(queue.results), 'calls': trace.calls, 'reason': packet['errorCode']}
    finally:
        service.close()


def check():
    direct = (('鸡哥，怎么查魔兽角色？', '/角色查询'), ('如何查团本成绩', '/角色团本查询'),
              ('怎么查大秘境记录', '/角色大米查询'), ('怎么分析WCL', '/战斗分析'),
              ('大腿点评怎么用', '/战斗详情-大腿'), ('怎么看菜鸡点评', '/战斗分析-菜鸡'),
              ('怎么查历史查询', '/状态'))
    trace = Trace()
    start = time.monotonic()
    for message, expected in direct:
        result = trace.writer.reply(message)
        assert command_hint(message) == result['text'] and expected in result['text']
        assert result['source'] == 'command' and result['modelCalls'] == 0
    elapsed = time.monotonic() - start
    assert elapsed < 1
    busy = saturated(trace)
    samples = [dynamic(message, trace, category) for category, message in (
        ('chat', '能聊天吗'), ('mplus', '我想看看朋友打钥匙的表现，有什么办法？'),
        ('capabilities', '你能做些什么呀？'))]
    print(json.dumps({'version': VERSION, 'commands': len(direct), 'commandModelCalls': 0,
                      'commandBatchMs': round(elapsed * 1000, 3), 'saturated': busy, 'samples': samples}))


check()
