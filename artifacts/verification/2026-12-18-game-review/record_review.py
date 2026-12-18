"""Export a minimal receipt. Service details, actor IDs and tokens stay private."""
import json
import os
from pathlib import Path
import re
import sys
import time
import tomllib

sys.path.append(str(Path(__file__).resolve().parents[2]))
from record_release import read, instant
from release_common import PRIVATE, REVISION, CLI, CODEX_HOME, manifest, process, digest, require, pid, show
from activate_web import UNITS, idle, PAIRS
from activate_candidate import UNITS as CAND_UNITS, verify as candidate_verify
from activate_official import verify_runtime, validate
from stage_official import UNITS as BOT_UNITS, ready_official
from stage_release import ROOT
from accept_web import Web, short, safe_json
from observe import service_errors


EVIDENCE = ROOT / 'review-0802/evidence'
TAG = 'v6'
BASE = PRIVATE / TAG
PIN = '26d73c62702a208dcd9a9cbcb21355b0c6cbe352dcd41412749ab15a43f201cf'
OFFICIAL = '9283743591adb0c36a190c10b3986bf2dce38893bca7e39fea9f081441eb1d07'
REPORT = Path(__file__).resolve().parent
RUNNER = REPORT.parent


def profiles():
    validate(OFFICIAL)
    verify_runtime(True)
    ready_official(time.time() - 22)
    services = []
    for unit in (*UNITS, *CAND_UNITS, *BOT_UNITS):
        _, env = process(unit)
        profile = CODEX_HOME / (env['WOW_CODEX_PROFILE'] + '.config.toml')
        data = tomllib.loads(profile.read_text())
        require(data['model'] == 'gpt-6.3-astra' and data['model_reasoning_effort'] == 'xhigh'
                and env['WOW_CODEX_RUNTIME_REVISION'] == REVISION
                and Path(env['WOW_CODEX_BIN']).resolve() == CLI / 'bin/codex', 'wrong model in ' + unit)
        services.append(unit)
    return {'slug':'gpt-6.3-astra', 'effort':'xhigh', 'cli':'0.179.0', 'revision':REVISION, 'services':services}


def tests():
    sets = {}
    for name in ('backend-v6-final', 'native-v6', 'pg-v6', 'recovery-v6', 'coalescing-v6'):
        log = (EVIDENCE / (name + '.log')).read_text()
        suites = re.findall(r'Ran (\d+) tests? in [\d.]+s\s+OK(?: \(skipped=(\d+)\))?', log)
        require(len(suites) == (1 if name in ('recovery-v6', 'coalescing-v6') else 2),
                'missing successful test receipt: ' + name)
        sets[name] = [{'total':int(a),'skipped':int(b or 0)} for a,b in suites]
    log = re.sub(r'\x1b\[[\d;]*m', '', (EVIDENCE / 'frontend-final.log').read_text())
    require(re.search(r'Tests\s+359 passed', log), 'frontend tests missing')
    sets['frontend'] = {'passed':359, 'typecheck':True, 'lint':True}
    check = (EVIDENCE / 'ui-mismatch-after.log').read_text()
    require('tsc -p tsconfig.json' in check and 'eslint apps/' in check and 'error TS' not in check, 'typecheck/lint')
    for site in ('candidate', 'production'):
        build = re.sub(r'\x1b\[[\d;]*m', '', (EVIDENCE / ('build-' + site + '-v5.log')).read_text())
        require('compiled with 2 warnings' in build and 'asset size limit' in build and
                'entrypoint size limit' in build, 'unexpected build result')
    sets['h5'] = {'builds':2,'sizeWarningsPerBuild':2}
    return sets


def read_turns(web):
    turns = []
    cases = ('classic', 'follow', 'link', 'retail', 'nonlive', 'poe2', 'simc')
    if web.target == 'candidate':
        cases += ('hardcore', 'generic')
    sessions = read(web.storage / 'conversations.json')
    for case in cases:
        receipt = read(web.storage / ('passed-' + case + '.json'))
        require(receipt['status']=='succeeded' and receipt['revision']==REVISION and not receipt['error']
                and receipt['event']=='completed' and receipt['case']==case, 'unverified conversation')
        key = case if case in ('classic','poe2','hardcore','generic') else 'classic'
        with web.connect() as connection:
            rows = connection.execute("""SELECT r.id, extract(epoch from r.finished_at-r.started_at),a.content
                FROM chat.agent_runs r JOIN chat.messages a ON a.id=r.assistant_message_id
                WHERE r.conversation_id=%s AND r.runtime_revision=%s AND r.status='succeeded'""",
                (sessions[key], REVISION)).fetchall()
        stamp, answer = next(row[1:] for row in rows if short(row[0]) == receipt['runHash'])
        require(short(answer)==receipt['answerHash'], 'persisted answer changed')
        receipt['seconds'] = round(float(stamp),3)
        turns.append({k:v for k,v in receipt.items() if k not in ('revision','error')})
    scopes = [r['researchHash'] for r in turns]
    require(len(set(scopes[:4]))==1 and scopes[0]!=scopes[4] and scopes[4]!=scopes[6], 'scope carry/reset mismatch')
    return turns


def check_site(target, m, browser_run):
    for key in ('PGPASSWORD','PGPASSFILE'):
        os.environ.pop(key,None)
    web = Web(TAG,PIN,target)
    require(not web.fixture.exists(), 'sessions remain')
    browser = read(EVIDENCE / f'browser-{target}-{TAG}-{browser_run}/browser.json')
    require(len(browser)==6 and {(r['width'],r['height'],r['tree']) for r in browser} ==
            {(w,h,v) for w,h in [(1440,1000),(390,844),(844,390)] for v in ['0_5','1_0']}, 'browser coverage')
    require(all(r['roundTrip'] for r in browser if r['tree']=='1_0'), 'candidate reimport')
    require(m[target+'Pin']==digest(EVIDENCE / f'web-{target}-{TAG}.sha256'), 'wrong Web manifest')
    previous = read(web.storage / 'previous.json')
    original = read(web.storage / 'original-v2.json')
    overlap = read(web.storage / 'overlap.json') if target=='candidate' else []
    if target=='candidate':
        require(len(overlap)==4 and all(r['code']=='OK' for r in overlap), 'failed simultaneous requests')
    require(all(v['secondOwnerDenied'] for v in original.values()), 'original owner isolation')
    touch = read(EVIDENCE / f'browser-{target}-{TAG}-touch1/touch.json')
    require(len(touch)==2 and all(t['weapon'] and t['focus'] and t['clear'] and t['search'] for t in touch),
            'missing touch checks')
    require(all(v['secondOwnerDenied'] for v in previous.values()), 'owner isolation')
    actions = read(BASE / ('candidate-release' if target=='candidate' else 'web-release-r2') / 'activation.json')
    require(actions['manifest']==PIN and actions['unchanged']==8, 'activation drift')
    units = CAND_UNITS if target=='candidate' else PAIRS['chickenbro_prod']
    require(all(pid(u)==actions['pids'][u] and show(u,'NRestarts')==actions['starts'][u] for u in units),
            'target restarted')
    return {'files':len(m[target+'Files']), 'filesSha256':m[target+'Pin'], 'h5':m[target],
            'chat':read_turns(web), 'pob':read(web.storage / 'pob.json'), 'simc':read(web.storage / 'simc.json'),
            'browser':browser, 'previous':previous, 'initialRelease':original, 'touch':touch, 'overlap':overlap,
             'unchangedOtherProcesses':actions['unchanged'],
            'switchAndChecksSeconds':round(actions['after']-actions['before'],3)}


def run(mode, candidate_run, production_run=''):
    require(mode in ('candidate', 'final'), 'invalid mode')
    m = manifest(TAG,PIN)
    old = manifest('v5',m['parentManifest'])
    require(m['base']==old['backend'], 'parent changed')
    candidate_verify(m)
    drill = BASE / 'candidate-drill'
    require(read(drill / 'activation.json')['manifest']==PIN and read(drill / 'offline.json')['apiStopped']
            and read(drill / 'restored.json')['manifest']==m['parentManifest'], 'missing offline drill')
    result = {
        'baseGit':m['baseGit'], 'priorApp':m['base'], 'priorH5':m['oldWeb'], 'parentManifest':m['parentManifest'],
        'app':m['backend'], 'overlaySha256':m['overlaySha256'], 'overlayFiles':len(m['overlay']),
        'runtimeFiles':len(m['runtime']), 'manifestSha256':PIN, 'activatedByFileHash':True,
        'pushed':False,'productionDatabaseMigration':False, 'model':profiles(), 'tests':tests(),
        'recovery':{'candidateOfflineDrill':True,'productionRollbackPerformed':False,'oldReleaseRetained':True},
        'official':{'manifestSha256':OFFICIAL,'groups':2,'tools':False,'queryOnly':True,
                    'gatewayReady':True,'changedFiles':[],'groupSmokeSent':False},
        'executors':{**m['executors'], **{p.name:digest(p) for p in (RUNNER / 'qa-v6').glob('*.py')},
                     'run_review.sh':digest(RUNNER / 'operator-v6/run_review.sh'),
                     'touch_check.cjs':'063b4b253a293dc7e3e0f24d8453e48b827ed58790d74c13ca112d55218b114b',
                     'record_review.py':digest(Path(__file__)), 'review_browser.cjs':'51e3155da65afc97ed181686ab3d17cf84a5cbdd50a15801abe7471fe1040436'},
        'candidate':check_site('candidate',m,candidate_run)
    }
    path = BASE / ('candidate-verified.json' if mode=='candidate' else 'release.json')
    require(not path.exists(), 'receipt already written')
    if mode=='final':
        release = BASE / 'web-release-r2'
        active = read(release / 'activation.json')
        window = read(next(release.glob('window-*.json')))
        final = read(next(release.glob('final-*.json')))
        require(all(probe['errors']==0 and probe['sameProcesses'] and probe['queuesEmpty']
                    and probe['maxSeconds']<5 and all(s['allReady'] for s in probe['samples']) for probe in (window,final))
                and len(window['samples'])>=10 and window['duration']>=60, 'observation failed')
        require(service_errors(active['before'])==0 and all(idle(db) for db in PAIRS), 'service errors or queues')
        require(not list(BASE.glob('accept-*/temporary.json')), 'unrevoked sessions')
        gate = read(BASE / 'candidate-verified.json')
        require(gate['candidate']==result['candidate'] and gate['checkedEpoch']<active['before'],
                'Candidate must pass before production')
        result.update({'observation':window, 'finalReadiness':final, 'sessionsRevoked':True,
                       'servingVerifiedUTC':instant(active['after']), 'preflightSha256':digest(release/'preflight.json'),
                       'candidateVerifiedUTC':gate['checkedUTC'],'production':check_site('production',m,production_run)})
    result['checkedEpoch'] = time.time()
    result['checkedUTC'] = instant(result['checkedEpoch'])
    safe_json(path,result)
    print(mode, 'verified',digest(path))


if __name__=='__main__':
    run(*sys.argv[1:])
