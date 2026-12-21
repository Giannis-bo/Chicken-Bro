"""HTTPS business verification under two reserved owners. No login or real QQ events."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import quote
from uuid import uuid4

from accept_web import HOST, ORIGIN, LoopbackTLS, Web, now, safe_json, short
from deploy import (PORT, PRIVATE, REVISION, TOOLS, WEB_PIN, Release, database, locks, old,
                    official_backlog, pinned, process, ready_official, require, service, show)


class SessionMemory:
    def __init__(self, data):
        self.data = data

    def read_bytes(self):
        return json.dumps(self.data).encode()

    def unlink(self):
        self.data.clear()


class Checks(Web):
    def __init__(self, release, previous=False):
        self.target = release.target
        require(self.target in PORT, 'Web scope required')
        self.db = release.db
        self.prefix = '/poe2-candidate' if self.target == 'candidate' else ''
        self.storage = release.state / ('previous-accept' if previous else 'accept')
        self.storage.mkdir(mode=0o700, exist_ok=True)
        self.m = (pinned(PRIVATE / 'v6/manifest.json', WEB_PIN) if previous else
                  {self.target + 'Files': release.record['delivery'][self.target]})
        self.tag = short(release.pin + '/' + release.state.name)
        cwd, env = process(release.units[0])
        require(cwd == (release.previous if previous else release.backend) and database(env) == self.db
                and env['WOW_CODEX_RUNTIME_REVISION'] == REVISION, 'wrong active release')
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
        require(self.settings.web_origin == ORIGIN, 'unexpected Web origin')
        self.connect = PostgresConnectionFactory(self.settings).connection
        self.identity = PostgresIdentityRepository(self.connect)
        with self.connect() as c:
            require(c.execute('SELECT current_database()').fetchone()[0] == self.db, 'database mismatch')
        self.fixture = None

    def issue(self):
        from server.app.identity.test_accounts import TEST_ACCOUNT_IDS
        if self.prefix:
            owners = list(TEST_ACCOUNT_IDS.values())[:2]
            for key, owner in list(TEST_ACCOUNT_IDS.items())[:2]:
                self.identity.ensure_test_user(user_id=owner, display_name=f'测试账号 {key}', now=now())
        else:
            with self.connect() as c:
                owners = [r[0] for r in c.execute("SELECT DISTINCT user_id FROM identity.user_identities "
                          "WHERE provider='qq' AND provider_subject LIKE 'simc-all-smoke-%' ORDER BY user_id LIMIT 2")]
            require(not set(owners).intersection(TEST_ACCOUNT_IDS.values()), 'owner overlap')
        require(len(set(owners)) == 2, 'two reserved owners required')
        self.owner = str(owners[0])
        sessions = {k: {'token': self.new(), 'csrf': self.new(), 'owner': str(uid)}
                    for k, uid in zip('AB', owners)}
        self.fixture = SessionMemory({'cookie': self.settings.web_cookie_name,
            'csrfCookie': self.settings.web_csrf_cookie_name, 'sessions': sessions})
        for s in sessions.values():
            self.identity.issue_auth_session(token_hash=self.token_digest(s['token']), user_id=s['owner'],
                    kind='web_cookie', expires_at=now() + timedelta(minutes=20))
        for who in 'AB':
            self.api('/poe2/builds', who=who)
        self.api('/poe2/builds', who=None, expected=(401,))
        self.api('/chat/conversations', {'game': 'wow'}, csrf=False, expected=(403,))
        print(self.target, 'two reserved owners, guest 401, missing CSRF 403', flush=True)

    def api(self, path, body=None, **kw):
        if path == '/poe2/builds' and body is not None:
            # Route the existing dual-version fixture through the new asynchronous HTTP contract.
            require(not kw and 'source' in body, 'unexpected import')
            title = body['title'].replace('复核 V6', '架构验收 ' + self.tag)
            data = {**body, 'title': title, 'idempotencyKey': 'arch-' + short(title)}
            route = '/poe2/build-imports'
            request = super().api(route, data)
            require(super().api(route, data)['id'] == request['id'], 'duplicate admission')
            url = route + '/' + request['id']
            super().api(url, who='B', expected=(404,))
            end = time.monotonic() + 140
            while time.monotonic() < end:
                row = super().api(url)
                if row['status'] not in ('queued', 'running'):
                    require(row['status'] == 'succeeded' and row['build'], 'async import failed')
                    replay = super().api(route, data)
                    require(replay['id'] == row['id'] and replay['build']['id'] == row['build']['id'],
                            'completed replay diverged')
                    return row['build']
                time.sleep(1)
            raise RuntimeError('build import did not settle')
        return super().api(path, body, **kw)

    def counts(self):
        with self.connect() as c:
            return c.execute("""SELECT (SELECT count(*) FROM poe2.jobs WHERE user_id=%s),
                (SELECT count(*) FROM simc.simulation_jobs WHERE user_id=%s),
                (SELECT jsonb_agg(budget ORDER BY id) FROM chat.research_sessions WHERE user_id=%s)""",
                (self.owner, self.owner, self.owner)).fetchone()

    def poe2(self):
        import review_pob
        review_pob.check(self)
        before = self.counts()
        for item in json.loads((self.storage / 'builds.json').read_bytes()).values():
            bid, baseline = item['id'], item['baseline']
            path = '/poe2/jobs?buildId=' + bid + '&limit=1'
            detail = self.api('/poe2/builds/' + bid)
            page = self.api(path)
            require(detail['baselineJobId'] == page['baselineJobId'] == page['baseline']['id'] == baseline
                    and [j['id'] for j in page['items']] == [item['job']], 'off-page baseline missing')
            second = path + '&cursor=' + page['nextCursor']
            follow = self.api(second)
            require(follow['nextCursor'] is None and [j['id'] for j in follow['items']] == [baseline],
                    'second page diverged')
            self.api(second, who='B', expected=(404,))
        require(self.counts() == before, 'PoE2 reads changed jobs or budgets')
        print(self.target, 'both engines, async replay, two pages, owner and budgets verified', flush=True)

    def browser(self):
        data = self.fixture.data
        fixture = {**data['sessions']['A'], 'tag':self.tag, 'prefix':self.prefix,
                   'cookie':data['cookie'], 'csrfCookie':data['csrfCookie'],
                   'builds':json.loads((self.storage/'builds.json').read_bytes()),
                   'simc':json.loads((self.storage/'simc.json').read_bytes())}
        fixture.pop('owner')
        before = self.counts()
        node = '/opt/chickenbro-candidates/poe2-20260918/runtime/node-v22.19.0-linux-x64/bin/node'
        # The guest process receives only the reserved A session via a pipe.
        script = (TOOLS/'browser_release.cjs').read_text()
        result = subprocess.run(['/usr/sbin/runuser','-u','ubuntu','--',node,'-e',script],
                cwd='/tmp', env={'PATH':'/usr/bin:/bin','HOME':'/home/ubuntu','LANG':'C.UTF-8'},
                input=json.dumps(fixture).encode(), capture_output=True, timeout=720)
        if result.returncode:
            report = re.search(r'browser check failed ([a-zA-Z0-9_\. \-\u4e00-\u9fff]{1,120})',
                               result.stderr.decode('utf-8','replace'))
            raise RuntimeError(report[0] if report else 'browser startup failed')
        rows = json.loads(result.stdout)
        require(len(rows)==6 and self.counts() == before, 'browser changed work or quota')
        safe_json(self.storage/'browser.json', rows)
        print(self.target, 'verified 3 viewports and 2 trees, no submitted jobs', flush=True)

    def outage(self, release):
        from review_pob import source
        require(self.target == 'candidate' and release.state.name == 'candidate-drill',
                'fault injection is Candidate drill only')
        origin = json.loads((release.state / 'retry.json').read_bytes())
        bid = origin['buildId']
        release.material(True)
        release.check_recoverable()
        job_key, import_key = str(uuid4()), str(uuid4())
        try:
            service('stop', release.units[1])
            require(show(release.units[1], 'ActiveState') == 'inactive', 'consumer not stopped')
            job = self.api('/poe2/jobs', {'buildId':bid, 'changes':{'level':84}, 'idempotencyKey':job_key})
            task = self.api('/poe2/build-imports', {'source':source('1_0')[0],
                'title':'接续验收 ' + self.tag, 'idempotencyKey':import_key})
            require(job['status'] == task['status'] == 'queued', 'expected both jobs queued')
            safe_json(release.state/'outage.json', {'job':job['id'], 'task':task['id'],
                      'jobKey':job_key, 'importKey':import_key})
            print('candidate consumer offline, one calculation and one import queued', flush=True)
        finally:
            release.run('rollback')

    def verify_outage(self):
        from review_pob import source
        record = json.loads((self.storage.parent/'outage.json').read_bytes())
        for _ in range(180):
            job = self.api('/poe2/jobs/' + record['job'])
            task = self.api('/poe2/build-imports/' + record['task'])
            if all(row['status'] not in ('queued','running') for row in (job, task)):
                break
            time.sleep(1)
        require(job['status'] == task['status'] == 'succeeded' and job['result']['summary']['level'] == 84
                and task['build']['id'] != job['buildId'], 'failed to continue queued work')
        before = self.counts()
        replay = self.api('/poe2/jobs', {'buildId':job['buildId'], 'changes':{'level':84},
                          'idempotencyKey':record['jobKey']})
        same = self.api('/poe2/build-imports', {'source':source('1_0')[0],
                    'title':'接续验收 ' + self.tag, 'idempotencyKey':record['importKey']})
        require((replay['id'],same['id']) == (record['job'],record['task']), 'queued identity changed')
        self.check_overview(job['buildId'])
        with self.connect() as c:
            attempts = c.execute("""SELECT j.attempt_count,r.attempt_count FROM poe2.jobs j
                JOIN poe2.build_import_requests r ON j.user_id=r.user_id
                WHERE j.user_id=%s AND j.id=%s AND r.id=%s""",
                (self.owner,record['job'],record['task'])).fetchall()
        require(attempts == [(1,1)] and before == self.counts(), 'duplicate recovery work')
        print('candidate resumed calculation and import once each, two idempotent replays', flush=True)

    def check_overview(self, bid):
        first = self.api('/poe2/jobs?buildId=' + bid + '&limit=1')
        baseline = first['baseline']['id']
        before = self.counts()
        for _ in range(2):
            overview = self.api('/poe2/jobs', {'buildId':bid, 'changes':{},
                                'idempotencyKey':'overview:' + bid})
            require(overview['id'] == baseline and overview['status'] == 'succeeded', 'old H5 lost baseline')
        require(before == self.counts(), 'old H5 submitted duplicate work')

    def retry_across_rollback(self, seed):
        from concurrent.futures import ThreadPoolExecutor
        from review_pob import source
        require(self.target == 'candidate' and self.storage.parent.name == 'candidate-drill',
                'compatibility exercise is only for Candidate')
        path = self.storage.parent / 'retry.json'
        if seed and not path.exists():
            safe_json(path, {'import': str(uuid4()), 'keys': [str(uuid4()), str(uuid4())]})
        receipt = json.loads(path.read_bytes())
        before = self.counts()
        payload = {'source':source('1_0')[0], 'title':'回退兼容 ' + self.tag, 'idempotencyKey':receipt['import']}
        request = self.api('/poe2/build-imports', payload)
        self.api('/poe2/build-imports/' + request['id'], who='B', expected=(404,))
        if not seed:
            require(request['id'] == receipt['requestId'] and request['status'] == 'succeeded',
                    'import not replayed immediately')
        for _ in range(120):
            task = self.api('/poe2/build-imports/' + request['id'])
            if task['status'] not in ('queued','running'):
                break
            time.sleep(1)
        require(task['status'] == 'succeeded', 'compatibility build unavailable')
        bid = task['build']['id']
        baseline = self.api('/poe2/builds/' + bid)['baselineJobId']
        require(baseline, 'missing compatibility baseline')

        def submit(key):
            return self.api('/poe2/jobs', {'buildId':bid, 'changes':{'level':85}, 'idempotencyKey':key})

        with ThreadPoolExecutor(max_workers=2) as pool:
            pair = list(pool.map(submit, receipt['keys']))
        jid = pair[0]['id']
        require(pair[1]['id'] == jid, 'replay created a duplicate job')
        for _ in range(140):
            job = self.api('/poe2/jobs/' + jid)
            if job['status'] not in ('queued','running'):
                break
            time.sleep(1)
        require(job['status'] == 'succeeded' and job['result']['summary']['level'] == 85,
                'compatibility calculation failed')
        with self.connect() as c:
            aliases = c.execute("""SELECT count(*) FROM poe2.job_replays WHERE user_id=%s
                                 AND request_key=ANY(%s) AND job_id=%s""",
                                (self.owner, receipt['keys'], jid)).fetchone()[0]
        require(aliases == 1, 'expected one primary and one alias')
        fingerprints = {'requestId':task['id'], 'buildId':bid, 'baseline':baseline, 'job':jid,
                        'output':job['result']['outputSha256']}
        if seed:
            safe_json(path, {**receipt, **fingerprints})
        else:
            require(all(receipt[k] == v for k,v in fingerprints.items()) and self.counts() == before,
                    'rollback replay changed outcomes or budget')
        if seed:
            self.check_overview(bid)
        print(self.target, 'compatibility', 'seed' if seed else 'replay', 'import=1 jobs=2 alias=1', flush=True)

    def roundtrip(self):
        from concurrent.futures import ThreadPoolExecutor
        import review_history
        before = self.counts()
        review_history.history(self, 'v6')
        require(self.counts() == before, 'historical reads changed jobs or budget')
        current = json.loads((self.storage / 'builds.json').read_bytes())['1_0']
        candidate = self.api('/poe2/jobs/' + current['job'])['result']
        rebuilt = self.api('/poe2/builds', {'source': candidate['exportCode'], 'title': '复核 V6 候选回读'})
        require(rebuilt['inputSha256'] == candidate['outputSha256'] and
                rebuilt['summary']['level'] == candidate['summary']['level'], 'round trip mismatch')
        primary = self.api('/poe2/builds/' + current['id'])
        require(primary['inputSha256'] != rebuilt['inputSha256'], 'distinct inputs required')
        self.api('/poe2/builds/' + rebuilt['id'] + '/tree', who='B', expected=(404,))
        print(self.target, 'previous histories and reimported candidate hash and level verified', flush=True)
        if self.target != 'candidate':
            return

        def fetch(build):
            t = time.monotonic()
            tree = self.api('/poe2/builds/' + build['id'] + '/tree')
            require(tree['buildId'] == build['id'] and tree['inputSha256'] == build['inputSha256']
                    and tree['treeVersion'] == '1_0' and len(tree['nodes']) == current['nodes'], 'overlap mismatch')
            return round(time.monotonic()-t, 3)

        before = self.counts()
        with ThreadPoolExecutor(max_workers=4) as pool:
            durations = list(pool.map(fetch, [primary, rebuilt]*2))
        require(max(durations) < 65 and self.counts() == before, 'overlapping tree reads failed')
        print(self.target, 'overlap seconds', durations, flush=True)

    def simc(self):
        import accept_simc
        accept_simc.check(self)
        before = self.counts()
        expected = {r['jobHash']: r['metric'] for r in json.loads((self.storage / 'simc.json').read_bytes())}
        route = '/simc/jobs?view=workbench&scenarioVersion=6&limit=2'
        first = self.api(route)
        second = self.api(route + '&cursor=' + quote(first['nextCursor'], safe=''))
        recent = first['items'] + second['items']
        require(len(set(r['id'] for r in recent)) == len(recent) and {
            short(r['id']): r['metric']['value'] for r in recent if short(r['id']) in expected
        } == expected, 'history differs from verified jobs')
        other = self.api('/simc/jobs?limit=50', who='B')
        require(not set(expected).intersection(short(r['id']) for r in other['items']), 'foreign SimC job')
        require(self.counts() == before, 'SimC reads changed jobs or budgets')
        print(self.target, 'paged SimC history agrees with the three worker results', flush=True)

    def chat(self, game):
        require(game in ('wow', 'poe2'), 'game required')
        if game == 'wow':
            key = json.loads((self.storage / 'smoke-snapshot.json').read_bytes())['multi']
            expected = json.loads((self.storage / 'simc.json').read_bytes())[1]
            with self.connect() as c:
                jid = c.execute("SELECT id FROM simc.simulation_jobs WHERE user_id=%s AND idempotency_key=%s "
                                "AND status='succeeded'", (self.owner, key)).fetchone()[0]
            require(short(jid) == expected['jobHash'], 'incorrect job')
            prompt = (f'/新研究\n魔兽世界正式服。只通过我的模拟工具读取已有模拟任务 {jid}，'
                      '仅回复目标数和保留一位小数的 DPS，不要提交任务、外查或分析。')
        else:
            info = json.loads((self.storage / 'builds.json').read_bytes())['1_0']
            prompt = (f"请用我的 POE2 工具分别读取构筑 {info['id']} 和基线任务 {info['baseline']}，"
                      "简短列出主技能、天赋树版本和第三武器组已分配点数（用几「点」表述）。仅做这两次读取，不修改、不提交、不外查。")
        before = self.counts()[:2]
        create = {'game': game, 'title': f'架构验收 {self.tag} {game}'}
        key = str(uuid4())
        created = self.api('/chat/conversations', create, key=key)
        conv = created['id']
        require(created['game'] == game and self.api('/chat/conversations', create, key=key)['id'] == conv,
                'conversation game/idempotency')
        path = '/chat/conversations/' + conv
        self.api(path, who='B', expected=(404,))
        marker = str(uuid4())
        events = self.api(path + '/messages/stream?includeProgress=true',
                          {'content': prompt, 'clientMessageId': marker}, stream=True)
        with self.connect() as c:
            row = c.execute("""SELECT r.id,r.status,r.runtime_revision,a.content,e.draft_answer
                FROM chat.agent_runs r JOIN chat.messages q ON q.id=r.user_message_id AND q.user_id=r.user_id
                JOIN chat.executions e ON e.run_id=r.id AND e.user_id=r.user_id
                LEFT JOIN chat.messages a ON a.id=r.assistant_message_id AND a.user_id=r.user_id
                WHERE r.user_id=%s AND r.conversation_id=%s AND q.client_message_id=%s""",
                            (self.owner, conv, marker)).fetchone()
            require(row and events, 'missing receipt')
            tools = c.execute("SELECT operation,state FROM chat.tool_results WHERE run_id=%s ORDER BY started_at",
                              (row[0],)).fetchall()
        answer = row[3] or ''
        deltas = [e['text'] for e in events if e['type'] == 'delta']
        result = {'game': game, 'event': events[-1]['type'], 'count': len(events), 'deltas': len(deltas),
                  'runHash': short(row[0]), 'status': row[1], 'revision': row[2], 'tools': tools,
                  'answerHash': short(answer)}
        safe_json(self.storage / (game + '-' + short(row[0]) + '.json'), result)
        print(json.dumps(result), flush=True)
        require(row[1] == 'succeeded' and row[2] == REVISION and events[-1]['type'] == 'completed'
                and answer and events[-1]['text'] == answer, 'terminal receipt mismatch')
        require(''.join(deltas) == (row[4] or '') and [e['sequence'] for e in events] == list(range(1, len(events)+1)),
                'stream out of order or draft missing')
        require(answer in [m.get('content') for m in self.api(path)['messages']], 'persisted answer mismatch')
        self.api(path, who='B', expected=(404,))
        require(before == self.counts()[:2], 'unexpected additional calculation')
        done = {op for op, state in tools if state == 'completed'}
        if game == 'poe2':
            require({'poe2.get', 'poe2.job_get'} <= done and not any(
                op in ('poe2.import','poe2.calculate') for op,_ in tools), 'unexpected tools for PoE2')
            require(('火球' in answer or 'fireball' in answer.lower()) and re.search(r'1[._]0', answer)
                    and re.search(r'(1|一)\s*[*]*\s*点', answer), 'POE2 details mismatch')
        else:
            numbers = answer.replace(',', '').replace('，', '')
            require(('5' in numbers or '五' in numbers) and f"{expected['metric']:.1f}" in numbers, 'DPS mismatch')
            require(done and not any('submit' in op for op,_ in tools), 'missing read or unexpected submission')
        print(self.target, game, 'tool truth, persisted stream and owner verified', flush=True)


def guidance(release):
    unit = release.units[0]
    cwd, proc = process(unit)
    require(release.target == 'qqbot' and show(unit,'User') == 'ubuntu' and cwd == release.backend,
            'unexpected guidance runtime')
    env = {k: proc[k] for k in ('HOME','WOW_CODEX_BIN','WOW_CODEX_HOME','CODEX_HOME',
             'WOW_CHICKENBRO_CODEX_ENABLED','WOW_CODEX_PROFILE','WOW_CODEX_JOBS_DIR','WOW_CODEX_RUNTIME_REVISION')}
    # Use the same network settings the deployed adapter allows. Keep QQ
    # credentials and the database environment out of the isolated process.
    network = ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY',
               'http_proxy','https_proxy','all_proxy','no_proxy')
    env.update({k:proc[k] for k in network if k in proc})
    env.update(PATH='/usr/local/bin:/usr/bin:/bin', USER='ubuntu', LANG='C.UTF-8')
    result = subprocess.run(['/usr/sbin/runuser', '-u', 'ubuntu', '--preserve-environment', '--',
                             '/opt/chickenbro-qq-official-runtime/bin/python','-I','-B','-'],
                            input=(TOOLS/'accept_guidance.py').read_bytes(), cwd=cwd, env=env,
                            capture_output=True, timeout=175)
    require(result.returncode == 0, 'tool-free guidance failed')
    receipt = json.loads(result.stdout)
    require(receipt['status'] == 'ready' and receipt['modelCalls'] == 1 and '/角色查询' in receipt['text'],
            'guidance not grounded in supported commands')
    print('official guidance verified', receipt['modelCalls'], 'call, no gateway, no transport')


def sample(target):
    if target == 'qqbot':
        ready_official(time.time()-24, timeout=4)
        heartbeat = Path('/var/lib/chickenbro/qq-official/worker-heartbeat.json')
        official_backlog(heartbeat)
        return
    conn = LoopbackTLS(HOST, timeout=5)
    prefix = '/poe2-candidate' if target == 'candidate' else ''
    conn.request('GET', prefix + '/api/v2/health/readiness')
    response = conn.getresponse()
    require(response.status == 200 and 'no-store' in response.getheader('Cache-Control', ''), 'probe cache or HTTP')
    data = json.loads(response.read())
    conn.close()
    require(data['stale'] is False and 0 <= (now()-datetime.fromisoformat(data['sampledAt'])).total_seconds() <= 5,
            'probe stale')
    components = data['components']
    require({'worker_chat','worker_simc','worker_poe2','worker_poe2_import','worker','database','codex','simc'}
            <= components.keys(), 'lane missing')
    degraded = {k for k,v in components.items() if v['status'] != 'ready'}
    require(not degraded or (target == 'candidate' and degraded == {'qq_connect'}), 'degraded dependencies')
    require(data['status'] == ('partial' if degraded else 'ready'), 'readiness inconsistency')


def observe(release):
    mark = json.loads((release.state / 'activated.json').read_bytes())
    delays = []
    start = time.monotonic()
    for i in range(11):
        if i:
            time.sleep(6.05)
        point = time.monotonic()
        sample(release.target)
        delays.append(round((time.monotonic()-point)*1000, 2))
    elapsed = time.monotonic()-start
    require(elapsed >= 60 and max(delays) < 3000, 'observation latency')
    # Keep journal messages private. Only return counts.
    failures = 0
    for unit in release.units:
        require(show(unit, 'NRestarts') == '0', 'intervening service restart')
        lines = subprocess.check_output(['journalctl', '--no-pager', '-q', '-o', 'json',
                '-u', unit, '--since', '@' + str(int(mark['since']))]).splitlines()
        for line in lines:
            record = json.loads(line)
            msg = str(record.get('MESSAGE', ''))
            if int(record.get('PRIORITY', 6)) < 4 or re.search(
                    r'Traceback \(most recent call last\)|ERROR:|HTTP/[0-9.]+[" ]+5\d\d\b', msg):
                failures += 1
    record = {'target': release.target, 'samples': len(delays), 'durationSeconds': round(elapsed, 2),
              'maxLatencyMs': max(delays), 'latencyMs':delays, 'errorsSinceStart': failures, 'observedAt': now().isoformat()}
    safe_json(release.state/'observation.json', record)
    print(json.dumps(record), flush=True)
    require(failures == 0, 'service errors need review')


def check(action, *args):
    require(os.geteuid() == 0 and __debug__, 'root and assertions required')
    os.umask(0o077)
    with locks():
        release = Release(*args)
        prev = action == 'previous'
        release.verify(not prev)
        if action == 'observe':
            observe(release)
        elif action == 'guidance':
            guidance(release)
        else:
            require(action in ('previous','seed','outage-drill','static','browser','simc','poe2','roundtrip','chat-wow','chat-poe2'), 'invalid action')
            w = Checks(release, previous=prev)
            if action in ('static','previous'):
                w.static()
            if action != 'static':
                try:
                    w.issue()
                    if action == 'previous':
                        for path in ('/chat/conversations', '/simc/jobs?view=workbench', '/poe2/builds'):
                            require(isinstance(w.api(path)['items'], list), 'compatibility check failed')
                        if release.state.name == 'candidate-drill':
                            w.verify_outage()
                            w.retry_across_rollback(False)
                        print(w.target, 'previous app history and authentication verified')
                    elif action == 'browser':
                        w.browser()
                    elif action == 'outage-drill':
                        w.outage(release)
                        prev = True
                    elif action == 'seed':
                        w.retry_across_rollback(True)
                    elif action == 'roundtrip':
                        w.roundtrip()
                    elif action == 'simc':
                        w.simc()
                    elif action == 'poe2':
                        w.poe2()
                    else:
                        w.chat(action[5:])
                finally:
                    if w.fixture is not None:
                        w.revoke()
        release.verify(not prev)
        print(action, 'verified on', release.target, flush=True)


if __name__ == '__main__':
    import traceback
    try:
        check(*sys.argv[1:])
    except Exception as error:
        frames = traceback.extract_tb(error.__traceback__)
        print(type(error).__name__, [(Path(f.filename).name, f.lineno) for f in frames[-6:]], flush=True)
        if type(error) is RuntimeError and Path(frames[-1].filename).parent == TOOLS:
            print(str(error)[:110])
        raise SystemExit(1) from None
