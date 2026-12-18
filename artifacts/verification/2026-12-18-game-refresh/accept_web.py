"""Exercise the actual HTTPS routes using short-lived sessions for reserved smoke identities only."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import sys
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from release_common import PRIVATE, REVISION, atomic, database, manifest, process, require

ORIGIN = 'https://www.chickenbro.cloud'
HOST = 'www.chickenbro.cloud'


class LoopbackTLS(http.client.HTTPSConnection):
    def connect(self):
        self.sock = ssl.create_default_context().wrap_socket(
            socket.create_connection(('127.0.0.1', 443), timeout=self.timeout), server_hostname=HOST)


def now():
    return datetime.now(timezone.utc)


def safe_json(path, data):
    atomic(path, (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode())


def short(value):
    return hashlib.sha256(str(value).encode()).hexdigest()[:16]


class Web:
    def __init__(self, tag, pin, target):
        self.m = manifest(tag, pin)
        require(target in ('candidate', 'production'), 'invalid scope')
        self.target = target
        self.prefix = '/poe2-candidate' if target == 'candidate' else ''
        unit = 'chickenbro-poe2-candidate-api' if self.prefix else 'chickenbro-api'
        self.db = 'chickenbro_poe2_candidate' if self.prefix else 'chickenbro_prod'
        cwd, env = process(unit)
        require(str(cwd) == self.m['backend'] and database(env) == self.db and
                env['WOW_CODEX_RUNTIME_REVISION'] == REVISION, 'wrong release')
        self.storage = PRIVATE / tag / ('accept-' + target)
        self.storage.mkdir(mode=0o700, exist_ok=True)
        self.fixture = self.storage / 'temporary.json'
        sys.path.insert(0, str(cwd))
        from server.app.identity.domain import digest, new_opaque_token
        from server.app.identity.repository import PostgresIdentityRepository
        from server.app.platform.config import AppSettings
        from server.app.platform.postgres import PostgresConnectionFactory
        self.token_digest = digest
        self.new = new_opaque_token
        for key in ('PGPASSFILE', 'PGPASSWORD'):
            if key in env:
                os.environ[key] = env[key]
        self.settings = AppSettings.from_env(env)
        require(self.settings.web_origin == ORIGIN, 'unexpected origin')
        self.connect = PostgresConnectionFactory(self.settings).connection
        self.identity = PostgresIdentityRepository(self.connect)
        with self.connect() as c:
            require(c.execute('SELECT current_database()').fetchone()[0] == self.db, 'database mismatch')

    def issue(self):
        from server.app.identity.test_accounts import TEST_ACCOUNT_IDS
        require(not self.fixture.exists(), 'unrevoked session')
        if self.prefix:
            owners = list(TEST_ACCOUNT_IDS.values())
            for key, owner in TEST_ACCOUNT_IDS.items():
                self.identity.ensure_test_user(user_id=owner, display_name=f'测试账号 {key}', now=now())
        else:
            with self.connect() as c:
                owners = [r[0] for r in c.execute("SELECT DISTINCT user_id FROM identity.user_identities "
                        "WHERE provider='qq' AND provider_subject LIKE 'simc-all-smoke-%' ORDER BY user_id LIMIT 2")]
                require(len(owners) == 2 and not set(owners).intersection(TEST_ACCOUNT_IDS.values()), 'missing owners')
        data = {'cookie': self.settings.web_cookie_name, 'csrfCookie': self.settings.web_csrf_cookie_name,
                'prefix': self.prefix, 'sessions': {}}
        for key, owner in zip(('A', 'B'), owners):
            data['sessions'][key] = {'token': self.new(), 'csrf': self.new(), 'owner': str(owner)}
        safe_json(self.fixture, data)
        try:
            for session in data['sessions'].values():
                self.identity.issue_auth_session(token_hash=self.token_digest(session['token']), user_id=session['owner'],
                        kind='web_cookie', expires_at=now() + timedelta(minutes=75))
            for who in ('A', 'B'):
                self.api('/poe2/builds', who=who)
            self.api('/poe2/builds', who=None, expected=(401,))
            self.api('/chat/conversations', {'game': 'wow'}, csrf=False, expected=(403,))
        except BaseException:
            self.revoke()
            raise
        print(self.target, 'two dedicated sessions valid, unauthenticated 401, missing CSRF 403')

    def revoke(self):
        data = json.loads(self.fixture.read_bytes())
        for session in data['sessions'].values():
            key = self.token_digest(session['token'])
            self.identity.revoke_auth_session(token_hash=key, kind='web_cookie', now=now())
            require(self.identity.resolve_auth_session(token_hash=key, kind='web_cookie', now=now()) is None,
                    'still active')
        self.fixture.unlink()  # This run's short-lived, revoked secret file only.
        print('revoked and verified', len(data['sessions']))

    def static(self):
        records = self.m[self.target + 'Files']
        for path, sha in records.items():
            conn = LoopbackTLS(HOST, timeout=25)
            conn.request('GET', self.prefix + '/' + path, headers={'Accept-Encoding': 'identity'})
            res = conn.getresponse()
            require(res.status == 200 and hashlib.sha256(res.read()).hexdigest() == sha, 'asset mismatch ' + path)
            conn.close()
        for suffix in ('/', '/poe2', '/simc'):
            conn = LoopbackTLS(HOST, timeout=25)
            conn.request('GET', self.prefix + suffix, headers={'Accept-Encoding': 'identity'})
            res = conn.getresponse()
            require(res.status == 200 and hashlib.sha256(res.read()).hexdigest() == records['index.html'],
                    'fallback mismatch ' + suffix)
            conn.close()
        print(self.target, len(records), 'HTTPS hashes and three entry points verified')

    def api(self, path, body=None, who='A', csrf=True, key=None, expected=(200, 201, 202), stream=False):
        headers = {'Origin': ORIGIN, 'Content-Type': 'application/json'}
        if who:
            data = json.loads(self.fixture.read_bytes())
            s = data['sessions'][who]
            headers['Cookie'] = data['cookie'] + '=' + s['token'] + '; ' + data['csrfCookie'] + '=' + s['csrf']
            if csrf:
                headers['X-CSRF-Token'] = s['csrf']
        if body is not None:
            headers['Idempotency-Key'] = key or str(uuid4())
        conn = LoopbackTLS(HOST, timeout=570 if stream else 95)
        conn.request('GET' if body is None else 'POST', self.prefix + '/api/v2' + path,
                     None if body is None else json.dumps(body).encode(), headers)
        res = conn.getresponse()
        raw = res.read()
        conn.close()
        if res.status not in expected:
            code = ''
            if raw.startswith(b'{'):
                code = str(json.loads(raw).get('code', ''))
            raise RuntimeError(f'{path.split("/")[1:3]}: HTTP {res.status} ' + (code if code.isidentifier() else ''))
        if stream:
            return [json.loads(line[5:]) for line in raw.splitlines() if line.startswith(b'data:')]
        return json.loads(raw)

    def chat(self, case):
        state = self.storage / 'conversations.json'
        records = json.loads(state.read_bytes()) if state.exists() else {}
        game = 'poe2' if case == 'poe2' else 'wow'
        if case in ('classic', 'poe2', 'hardcore', 'generic'):
            create = {'game': game, 'title': '12月版本验证 · ' + case}
            key = str(uuid4())
            created = self.api('/chat/conversations', create, key=key)
            conv = created['id']
            require(created['game'] == game and self.api('/chat/conversations', create, key=key)['id'] == conv,
                    'conversation game/idempotency')
            records[case] = conv
            safe_json(state, records)
        else:
            conv = records['classic']
        path = '/chat/conversations/' + conv
        self.api(path, who='B', expected=(404,))
        prompts = {
            'classic': '魔兽世界经典旧世永久服，联盟玩家可以创建萨满祭司吗？限两句话，不涉及怀旧资料片。',
            'follow': '那部落能创建圣骑士吗？仍然只说刚才这个版本，限两句话。',
            'retail': '改问魔兽世界正式服，联盟可以创建萨满吗？给一个可选种族即可，限两句话。',
            'nonlive': '/新研究\n我问的是怀旧服，能不能直接用这里的 SimC 模拟我的 60 级盗贼？只解释适用范围，不提交任务。',
            'hardcore': '魔兽世界官方经典旧世专家模式，死亡后能否在原专家服继续正常升级？两句话回答。',
            'generic': '魔兽世界里术士和法师有什么核心区别？只用一句话概括。',
            'poe2': '请通过我的构筑工具查询名为「版本验证 1.0 三武器组」的 POE2 构筑，读出主技能、天赋树版本和第三武器组的已分配点数。请简短回答，不修改构筑，不查询外网。',
        }
        if case == 'simc':
            key = json.loads((self.storage / 'smoke-snapshot.json').read_bytes())['multi']
            owner = json.loads(self.fixture.read_bytes())['sessions']['A']['owner']
            with self.connect() as c:
                jid = c.execute("SELECT id FROM simc.simulation_jobs WHERE user_id=%s AND idempotency_key=%s "
                                "AND status='succeeded'", (owner, key)).fetchone()[0]
            expected = json.loads((self.storage / 'simc.json').read_bytes())[1]
            require(short(jid) == expected['jobHash'], 'incorrect job')
            prompts[case] = (f'/新研究\n改问魔兽世界正式服。只读取我的已有模拟任务 {jid}，'
                             '查询目标数和 DPS。仅回复目标数和保留一位小数的 DPS，不要提交任务、外查或分析。')
        marker = str(uuid4())
        events = self.api(path + '/messages/stream?includeProgress=true',
                          {'content': prompts[case], 'clientMessageId': marker}, stream=True)
        with self.connect() as c:
            row = c.execute("""SELECT r.id,r.status,r.runtime_revision,r.public_error_code,a.content
                FROM chat.agent_runs r JOIN chat.messages q ON q.id=r.user_message_id
                LEFT JOIN chat.messages a ON a.id=r.assistant_message_id
                WHERE r.conversation_id=%s AND q.client_message_id=%s""", (conv, marker)).fetchone()
            require(row and events, 'missing receipt')
            tools = c.execute("SELECT operation,state FROM chat.tool_results WHERE run_id=%s ORDER BY started_at",
                              (row[0],)).fetchall()
        answer = row[4] or ''
        result = {'case': case, 'event': events[-1]['type'], 'count': len(events), 'runHash': short(row[0]),
                  'status': row[1], 'revision': row[2], 'error': row[3], 'tools': tools, 'answerHash': short(answer)}
        safe_json(self.storage / (case + '-' + short(row[0]) + '.json'), result)
        print(json.dumps(result, ensure_ascii=False))
        require(row[1] == 'succeeded' and events[-1]['type'] == 'completed' and answer, 'unsuccessful turn')
        require(row[2] == REVISION, 'wrong runtime receipt')
        if case == 'poe2':
            require(any('poe2' in t[0] for t in tools), 'no build tool')
        if case == 'simc':
            numbers = answer.replace(',', '').replace('，', '')
            require('5' in numbers and f"{expected['metric']:.1f}" in numbers, 'DPS did not match')
            require(tools and not any('submit' in t[0] for t in tools), 'missing read or unexpected submission')
        if case in ('classic', 'follow', 'hardcore', 'nonlive'):
            require(not any(t[0].startswith(('simc', 'raiderio', 'wcl', 'simulation')) for t in tools),
                    'unexpected retail tool')
        require(answer in json.dumps(self.api(path), ensure_ascii=False) or
                answer in [msg.get('content') for msg in self.api(path).get('messages', [])], 'history mismatch')
        # Synthetic test cases only. Exclude opaque identifiers, links and tool output.
        import re
        print(re.sub(r'[a-zA-Z0-9_-]{20,}|https?://\S+', '[…]', answer[:390]))


if __name__ == '__main__':
    os.umask(0o077)
    command, tag, pin, target, *args = sys.argv[1:]
    web = Web(tag, pin, target)
    {'issue': web.issue, 'revoke': web.revoke, 'static': web.static, 'chat': web.chat}[command](*args)
