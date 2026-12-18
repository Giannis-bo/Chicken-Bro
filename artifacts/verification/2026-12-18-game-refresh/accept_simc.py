"""Check a known public test character via the real Web API and worker."""
import json
import math
import sys
import time
from uuid import uuid4

from accept_web import Web, require, safe_json, short
from release_common import SIMC_HASH

COMMIT = '5f60698efee2d4fa245d35ddf6c5bb450e71667c'
BUILD = '12.1.7.71535'


def choice(snapshot, runtime):
    from server.app.simulation.talent_editor import talent_options, edit_talents, TalentEditError
    options = talent_options(snapshot['character'], snapshot['talents'], runtime['runtimeRevision'])
    require(options['catalogRevision'] == COMMIT, 'stale catalog')
    for node in options['nodes']:
        selected = next((e for e in node['entries'] if e['selectedRank'] > 0), None)
        alternative = next((e for e in node['entries'] if not e['selectedRank'] and e['tree'] in (1, 2)), None)
        if node['nodeType'] == 2 and selected and alternative:
            override = {'nodes': [{'nodeId': node['nodeId'], 'entryId': alternative['entryId'],
                                   'rank': selected['selectedRank']}]}
            try:
                edited = edit_talents(snapshot['talents'], snapshot['character'], runtime['runtimeRevision'], override)
            except TalentEditError:
                continue
            if len(edited['changes']) == 1:
                return override
    raise RuntimeError('no valid alternative')


def check(w):
    owner = json.loads(w.fixture.read_bytes())['sessions']['A']['owner']
    runtime = w.api('/simc/runtime')
    require(runtime['runtimeRevision'] == f'simc:managed:{COMMIT}:{SIMC_HASH}' and runtime['gameVersion'] == BUILD
            and runtime['status'] == 'available', 'identity mismatch')
    w.api('/simc/jobs', who=None, expected=(401,))
    state = w.storage / 'smoke-snapshot.json'
    if not state.exists():
        item = w.api('/simc/snapshots?view=workbench',
                     {'character': {'name': 'Giannis', 'region': 'cn', 'realm': 'silver-hand'}})
        require(item['readiness'] == 'READY_FOR_SIMC' and not item['blockers'], 'snapshot not ready')
        safe_json(state, {'id': item['id']})
    record = json.loads(state.read_bytes())
    sid = record['id']
    with w.connect() as c:
        row = c.execute('SELECT snapshot_json,raw_sha256 FROM simc.source_snapshots WHERE user_id=%s AND id=%s',
                        (owner, sid)).fetchone()
        require(row is not None and row[1], 'missing snapshot')
        snapshot = row[0]
    require(w.api('/simc/snapshots/' + sid)['readiness'] == 'READY_FOR_SIMC', 'snapshot blocked')
    w.api('/simc/snapshots/' + sid, who='B', expected=(404,))
    checks = []
    for case in ('single', 'multi', 'talent'):
        scenario = {'iterations': 100, 'maxTime': 60, 'fightStyle': 'Patchwerk', 'desiredTargets': 5 if case == 'multi' else 1,
                    'varyCombatLength': 0.2, 'raidBuffs': True, 'bloodlust': True}
        if case == 'talent':
            scenario['talentOverrides'] = choice(snapshot, runtime)
        key = record.setdefault(case, str(uuid4()))
        safe_json(state, record)
        body = {'snapshotId': sid, 'scenario': scenario}
        if case == 'single':
            w.api('/simc/jobs', body, who='B', expected=(404,))
        job = w.api('/simc/jobs', body, key=key)
        require(w.api('/simc/jobs', body, key=key)['id'] == job['id'], 'duplicate job')
        jid = job['id']
        path = '/simc/jobs/' + jid
        w.api(path, who='B', expected=(404,))
        for _ in range(140):
            detail = w.api(path + '?view=workbench&scenarioVersion=4&reportLocale=zhCN')
            if detail['status'] not in ('queued', 'running'):
                break
            time.sleep(1)
        require(detail['status'] == 'succeeded', 'job failed ' + str(detail.get('errorCode')))
        metric = detail['result']['metricValue']
        require(math.isfinite(metric) and metric > 0, 'nonpositive metric')
        loc = detail['result']['report']['localization']
        require(loc['gameVersion'] == BUILD and loc['catalogRevision'] and loc['status'] in ('complete', 'partial'),
                'localization mismatch')
        with w.connect() as c:
            proof, revision, compiler, status = c.execute("""SELECT r.result_json,j.runtime_revision,j.compiler_revision,q.status
                FROM simc.simulation_jobs j JOIN simc.simulation_results r ON r.job_id=j.id
                JOIN ops.job_queue q ON q.id=j.id AND q.aggregate_id=j.id AND q.domain='simc'
                WHERE j.user_id=%s AND j.id=%s""", (owner, jid)).fetchone()
        require(revision == runtime['runtimeRevision'] and compiler == 'chickenbro-simc-compiler-v6'
                and status == 'succeeded' and proof['effectiveConfig']['status'] == 'verified'
                and 'talents' in proof['effectiveConfig']['checked'], 'worker evidence mismatch')
        checks.append({'case': case, 'metric': metric, 'jobHash': short(jid), 'build': BUILD, 'revision': revision,
                       'compiler': compiler, 'config': 'verified', 'localization': loc['status'],
                       'catalog': loc['catalogRevision'], 'inputHash': short(row[1])})
        safe_json(w.storage / 'simc.json', checks)
        print(case, short(jid), metric, loc['status'], 'verified', flush=True)
    require(checks[0]['metric'] != checks[1]['metric'], 'missing scenario effect')
    print(w.target, 'three jobs succeeded, idempotency and second-user isolation verified')


if __name__ == '__main__':
    check(Web(*sys.argv[1:]))
