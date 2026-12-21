"""Private release probes. No QQ transport, user content, or account IDs in receipts."""
from collections import Counter
import json
import os
import re
import subprocess
import sys
import time

from accept_release import Checks, observe
from accept_web import safe_json, short
from deploy import ROOT, TOOLS, locks, process, require, show
from deploy_patch import Patch, PARENT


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
                            input=(TOOLS/'guidance_probe.py').read_bytes(), cwd=cwd, env=env,
                            capture_output=True, timeout=95)
    require(result.returncode == 0, 'tool-free guidance failed')
    receipt = json.loads(result.stdout)
    require(receipt['version'] == 'bounded-model-guidance-v3' and receipt['commandModelCalls'] == 0
            and receipt['commands'] == 7 and len(receipt['samples']) == 3
            and receipt['saturated'] == {'outputs': 1, 'calls': 0, 'reason': 'busy'},
            'guidance identity mismatch')
    safe_json(release.state / ('guidance-' + str(time.time_ns()) + '.json'), receipt)
    print(json.dumps(receipt), flush=True)
    for s in receipt['samples']:
        print('official guidance', json.dumps(s))
    require(any(s['calls'] == 1 and s['delivered'] == 'model' for s in receipt['samples']) and
            all(s['replySeconds'] <= 10.5 and s['outputs'] == 1 for s in receipt['samples']),
            'guidance deadline or dispatch failure')


def read_history(w):
    from server.app.simulation.application import (
        SimulationJobView, public_simulation_report, validated_simulation_result_provenance)
    from server.app.simulation.repository import PostgresSimulationRepository as Repo, _HISTORY_PROJECTION
    totals = Counter()
    counts = Counter()
    phase = 0
    with w.connect() as c:
        c.execute('SET TRANSACTION READ ONLY')
        with c.cursor(name='verify_report_history') as cursor:
            cursor.itersize = 16
            cursor.execute(f"""
                SELECT {_HISTORY_PROJECTION} FROM simc.simulation_results r
                LEFT JOIN simc.simulation_jobs j ON j.id=r.job_id AND j.user_id=r.user_id
                LEFT JOIN simc.source_snapshots s ON s.id=j.snapshot_id AND s.user_id=j.user_id
                WHERE r.result_json ? 'report' ORDER BY r.created_at DESC, r.id DESC LIMIT 3000""")
            for row in cursor:
                require(len(row) == 33 and row[0] and row[22], 'missing job or source')
                view = SimulationJobView(job=Repo._job_from_row(row[:11]),
                    result=Repo._result_from_row(row[11:22]), snapshot=Repo._snapshot_from_row(row[22:]))
                require(validated_simulation_result_provenance(view), 'unverified result provenance')
                report = public_simulation_report(view, localized=True)
                totals[report['localization']['status']] += 1
                counts[report['engine']['gameVersion']] += 1
                phase += int('phaseEvidence' in view.result.result)
    return {'reports': dict(totals), 'byBuild': dict(counts), 'phaseReports': phase,
            'validatedMetricsAndProvenance': sum(totals.values())}


def history(w):
    receipt = read_history(w)
    print(w.target, 'history', json.dumps(receipt), flush=True)
    safe_json(w.storage / 'history.json', receipt)
    totals = receipt['reports']
    require(sum(totals.values()) > 0 and set(totals) == {'complete'}, 'incomplete report history')


def snapshots(w, folder):
    snapshot = json.loads((folder / 'smoke-snapshot.json').read_bytes())
    rows = json.loads((folder / 'simc.json').read_bytes())
    require(len(rows) == 3 and {r['case'] for r in rows} == {'single','multi','talent'}, 'incomplete fixtures')
    result = []
    for row in rows:
        with w.connect() as c:
            job = c.execute("""SELECT id FROM simc.simulation_jobs WHERE user_id=%s AND snapshot_id=%s
                            AND idempotency_key=%s AND status='succeeded'""",
                            (w.owner, snapshot['id'], snapshot[row['case']])).fetchone()
        require(job and short(job[0]) == row['jobHash'], 'reserved owner job changed')
        path = '/simc/jobs/' + str(job[0])
        route = path + '?view=workbench&scenarioVersion=6&reportLocale=zhCN'
        w.api(route, who='B', expected=(404,))
        detail = w.api(route)
        report = detail['result']['report']
        names = report['localization']
        require(names['status'] == 'complete' and names['locale'] == 'zhCN'
                and names['gameVersion'] == '12.1.7.71535' and report['metric']['value'] == row['metric']
                and detail['result']['metricValue'] == row['metric'], 'report labels or metric changed')
        for group in ('abilities', 'buffs'):
            require(len(names[group]) == len(report[group]) > 0 and all(
                r['status'] == 'resolved' and re.search('[\u3400-\u9fff]',r['text'])
                and not re.search('未匹配|待收录|[a-zA-Z]',r['text']) for r in names[group]), 'missing or unverified label')
        entries = {item['text']: item for item in names['abilities']}
        for text, number, spell in (('先祖：熔岩爆裂', 221177, 447419),
                                    ('原始火元素：火焰冲击', 61029, 57984),
                                    ('原始风暴元素：呼啸狂风', 77942, 157331)):
            label = entries.get(text)
            require(label and label['sourceNpcId'] == number and label['spellId'] == spell
                    and label['method'] == 'engine_rule', 'source identity mismatch')
        result.append({'name':row['case'], 'id':str(job[0]), 'catalog':names['catalogRevision'],
                       'abilities':[r['text'] for r in names['abilities']], 'buffs':[r['text'] for r in names['buffs']]})
    return result


def browser(w, jobs):
    data = w.fixture.data
    fixture = {**data['sessions']['A'], 'prefix': w.prefix, 'cookie': data['cookie'],
               'csrfCookie': data['csrfCookie'], 'jobs': jobs}
    fixture.pop('owner')
    node = '/opt/chickenbro-candidates/poe2-20260918/runtime/node-v22.19.0-linux-x64/bin/node'
    result = subprocess.run(['/usr/sbin/runuser','-u','ubuntu','--',node,'-e',
                             (TOOLS / 'browser_reports.cjs').read_text()],
                             cwd='/tmp', env={'PATH':'/usr/bin:/bin','HOME':'/home/ubuntu','LANG':'C.UTF-8'},
                             input=json.dumps(fixture).encode(), capture_output=True, timeout=270)
    if result.returncode:
        report = re.search(r'browser check failed [a-zA-Z0-9_ .-]{1,90}', result.stderr.decode('utf8','replace'))
        raise RuntimeError(report[0] if report else 'browser startup failed')
    rows = json.loads(result.stdout)
    require(len(rows) == 3 * len(jobs), 'browser coverage mismatch')
    safe_json(w.storage / 'browser.json', rows)
    print(w.target, len(rows), 'browser report views, exact spell and buff lists verified')


def business(w, action):
    old = ROOT / PARENT / w.target / 'accept'
    prev = json.loads((old / 'smoke-snapshot.json').read_bytes())
    if action == 'simc':
        # Same reserved input, new idempotency keys. Keep the old jobs immutable.
        path = w.storage / 'smoke-snapshot.json'
        if not path.exists():
            safe_json(path, {'id': prev['id']})
        w.simc()
    if action == 'chat':
        w.chat('wow')
        return
    before = w.counts()
    jobs = snapshots(w, w.storage)
    historical = snapshots(w, old)
    require(len({j['id'] for j in jobs + historical}) == 6
            and len({j['catalog'] for j in jobs + historical}) == 1, 'new and previous reports not distinct or inconsistent')
    if action == 'browser':
        browser(w, jobs)
    require(w.counts() == before, 'read increased jobs or consumed quota')
    print(w.target, 'six current and previous owner-scoped reports with verified Chinese labels and metrics')


def main(action, *args):
    os.umask(0o077)
    require(os.geteuid() == 0 and __debug__, 'root and assertions required')
    with locks():
        release = Patch(*args)
        release.verify(True)
        if action == 'observe':
            observe(release)
        elif action == 'guidance':
            guidance(release)
        else:
            require(action in ('simc','browser','history','chat','static','readback'), 'unsupported Web action')
            w = Checks(release)
            if action == 'static':
                w.static()
            elif action == 'history':
                history(w)
            else:
                try:
                    w.issue()
                    business(w, action)
                finally:
                    if w.fixture:
                        w.revoke()
        release.verify(True)


if __name__ == '__main__':
    main(*sys.argv[1:])
