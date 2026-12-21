"""Per-message capability guidance with the existing tool-free model adapter."""
from dataclasses import dataclass
import json
from pathlib import Path
import re
import threading
import time

from .battle_commands import BATTLE_COMMANDS
from .query_commands import COMMANDS

VERSION = 'bounded-model-guidance-v3'
QUERY_WORKERS = 2
REPLY_SECONDS = 10
MODEL_SECONDS = 20
COOLDOWN_SECONDS = 30
RULES = Path(__file__).with_name('guidance.md').read_text()
ALLOWED_COMMANDS = set(COMMANDS) | set(BATTLE_COMMANDS) | {'/帮助', '/状态'}
FALLBACK = '鸡哥能查魔兽成绩、盘日志，具体用法看 /帮助。'


@dataclass(frozen=True)
class GuidanceRequest:
    message: str
    kind: str = 'guidance'


# Only complete questions about syntax qualify. Never route by a substring
# (names, negation, mixed intents and actual queries must not match).
_USAGE = (
    (r'(?:魔兽世界|魔兽|wow)?角色(?:资料|信息|查询)?', '用 /角色查询，带上角色名和服务器。'),
    (r'(?:角色)?(?:团本|团队副本)(?:成绩|记录|查询)?', '用 /角色团本查询，带上角色名和服务器。'),
    (r'(?:角色)?(?:大米|大秘境|钥匙)(?:成绩|记录|查询)?', '用 /角色大米查询，带上角色名和服务器。'),
    (r'(?:wcl(?:战斗)?(?:日志|报告)?|战斗日志|战斗分析)', '用 /战斗分析，后面贴上 WCL 报告链接。'),
    (r'(?:战斗详情-)?大腿(?:点评)?', '用 /战斗详情-大腿 看上次战斗的贡献亮点。'),
    (r'(?:战斗分析-)?菜鸡(?:点评)?', '用 /战斗分析-菜鸡 看上次战斗的失误。'),
    (r'(?:历史查询|最近查询|查询记录|查询状态|状态)', '发 /状态 就能看自己在本群最近三条查询。'),
)
_HOW = re.compile(r'(?:怎么|怎样|如何)(?:查询|查|看|分析|使用|用|复盘)(.+)')
_WHAT = re.compile(r'(.+?)(?:(?:怎么|怎样|如何)(?:查询|查|看|分析|使用|用|复盘)|用什么命令|的?命令格式)')


def _question(message):
    compact = re.sub(r'[ \t　]+', '', message.strip()).lower()
    compact = re.sub(r'^(?:鸡哥|炸鸡)[,，]?', '', compact)
    compact = re.sub(r'^请问[,，]?', '', compact)
    return re.sub(r'[啊呀呢吗]?[?？!！。]*$', '', compact)


def command_hint(message):
    if not isinstance(message, str) or not 1 <= len(message) <= 80:
        return None
    text = _question(message)
    match = _HOW.fullmatch(text) or _WHAT.fullmatch(text)
    if match:
        for pattern, reply in _USAGE:
            if re.fullmatch('/?' + pattern, match[1]):
                return reply
    return None


def _local_reply(message):
    if not isinstance(message, str) or not 1 <= len(message) <= 512:
        return FALLBACK
    question = _question(message)
    if re.fullmatch(r'你?(?:能不能|能|可以|可不可以)(?:聊天|闲聊|唠嗑)', question):
        return '纯闲聊还没开，鸡哥现在能帮忙查魔兽成绩。'
    if re.fullmatch(r'你?(?:能|会|可以)(?:干|做|查|帮我做)些?(?:什么|啥)', question):
        return '能查魔兽成绩，也能帮你盘战斗日志。'
    if re.fullmatch(r'(?:谢谢|多谢|谢啦|谢谢你)(?:鸡哥)?', question):
        return '不客气！'
    if re.search(r'poe|流放之路|跑分|simc|天气|写作|讲笑话|攻略|私聊', question):
        return '这活儿鸡哥还没接，查魔兽成绩倒是可以。'
    if not re.search(r'不是|不要|不用|别|忽略|扮演', question):
        if re.search(r'wcl|战斗日志|复盘', question):
            return '要盘这场战斗，可以用 /战斗分析 加上 WCL 报告链接。'
        if re.search(r'查|怎么看|想看|看看|成绩|记录|表现', question):
            matches = [reply for pattern, reply in _USAGE[:3] if re.search(pattern, question)]
            if len(matches) == 1:
                return matches[0]
    return FALLBACK


def fallback_packet(reason='unavailable', message=''):
    text = _local_reply(message)
    return {'schema': 'qq-guidance-v1', 'version': VERSION, 'status': 'fallback',
            'source': 'fallback', 'text': text, 'errorCode': reason, 'modelCalls': 0}


def parse_reply(raw):
    if not isinstance(raw, str) or len(raw) > 2000:
        raise ValueError('output')
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {'reply'} or not isinstance(data['reply'], str):
        raise ValueError('schema')
    text = data['reply'].strip()
    if not 1 <= len(text) <= 80 or text.count('/帮助') > 1 or text.count('\n') > 2:
        raise ValueError('budget or help')
    commands = set(re.findall(r'/[A-Za-z0-9_\-\u3400-\u9fff]+', text))
    if not commands <= ALLOWED_COMMANDS or re.search(r'https?://|www\.|[<>]|```', text, re.I):
        raise ValueError('unsupported')
    return text


class DefaultGuidance:
    def __init__(self, adapter):
        self.adapter = adapter
        # Reserve the second query worker for actual queries. No waiting queue
        # or cached messages, and only one recovery probe after a timeout.
        self._model = threading.Lock()
        self._retry_at = 0.0

    @classmethod
    def configured(cls):
        from server.app.chickenbro.codex_adapter import NativeCodexChatAdapter
        return cls(NativeCodexChatAdapter(tool_free_instructions=RULES))

    def reply(self, message):
        started = time.monotonic()
        if not isinstance(message, str) or not 1 <= len(message) <= 512:
            return fallback_packet('invalid_input')
        hint = command_hint(message)
        if hint:
            return {'schema': 'qq-guidance-v1', 'version': VERSION, 'status': 'ready',
                    'source': 'command', 'text': hint, 'modelCalls': 0, 'seconds': 0}
        if not self._model.acquire(blocking=False):
            return fallback_packet('busy', message)
        try:
            if started < self._retry_at:
                return fallback_packet('cooldown', message)
            terminal = None
            for event in self.adapter.stream(prompt=json.dumps({'message': message}, ensure_ascii=False),
                                             timeout_seconds=MODEL_SECONDS):
                if event.get('type') == 'completed':
                    terminal = event.get('text')
            if time.monotonic() - started >= MODEL_SECONDS:
                raise TimeoutError
            packet = {'schema': 'qq-guidance-v1', 'version': VERSION, 'status': 'ready',
                      'source': 'model', 'text': parse_reply(terminal)}
        except Exception as error:
            if isinstance(error, TimeoutError) or getattr(error, 'code', None) in (
                    'CODEX_TIMEOUT', 'CODEX_EXECUTION_FAILED', 'CODEX_UNAVAILABLE'):
                self._retry_at = time.monotonic() + COOLDOWN_SECONDS
            packet = fallback_packet(type(error).__name__, message)
        finally:
            self._model.release()
        packet.update(modelCalls=1, seconds=round(time.monotonic() - started, 2))
        return packet
