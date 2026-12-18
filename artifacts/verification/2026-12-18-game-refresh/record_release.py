"""Export only aggregate checks and hashed receipts for the dedicated smoke identities."""
import json
from datetime import datetime, timezone
from pathlib import Path
import re
import sys
import tomllib

from release_common import PRIVATE, REVISION, CLI, CODEX_HOME, manifest, process, digest, require
from activate_web import UNITS, check_packages, verify
from activate_candidate import UNITS as CAND_UNITS
from activate_official import verify_runtime, validate
from stage_official import UNITS as BOT_UNITS, RECORD, ready_official
from stage_release import ROOT
from accept_web import Web, short, safe_json
from observe import service_errors

EVIDENCE = ROOT / 'evidence'


def read(path):
    return json.loads(path.read_bytes())


def instant(epoch):
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


def turns(w, tag, target):
    folder = PRIVATE / tag / ('accept-' + target)
    result = []
    for item in sorted(folder.glob('*.json')):
        if not re.fullmatch(r'(classic|follow|retail|hardcore|nonlive|poe2|simc)-[0-9a-f]{16}\.json', item.name):
            continue
        check = read(item)
        require(check['status'] == 'succeeded' and check['revision'] == REVISION and not check['error']
                and check['event'] == 'completed', 'unverified conversation')
        if folder == w.storage:
            key = check['case'] if check['case'] in ('classic', 'poe2', 'hardcore') else 'classic'
            conv = read(folder / 'conversations.json')[key]
            with w.connect() as c:
                rows = c.execute("""SELECT r.id,extract(epoch from r.finished_at - r.started_at),
                    extract(epoch from min(t.started_at) - r.started_at),sum(extract(epoch from t.finished_at-t.started_at))
                    FROM chat.agent_runs r LEFT JOIN chat.tool_results t ON t.run_id=r.id
                    WHERE r.conversation_id=%s AND r.runtime_revision=%s GROUP BY r.id""", (conv, REVISION))
                duration, first, tools = next(row[1:] for row in rows if short(row[0]) == check['runHash'])
                check['seconds'] = round(float(duration), 3)
                if first is not None:
                    check['firstToolSeconds'] = round(float(first), 3)
                    check['toolSeconds'] = round(float(tools), 3)
        result.append({k: v for k, v in check.items() if k not in ('error', 'revision')})
    return result


def tests():
    checks = {}
    for stem in ('backend-v2', 'poe2-unit-final', 'scope-v2', 'poe-db', 'poe-db-native',
                 'poe-dual', 'legacy-engine', 'real-engine-v2', 'character-legacy',
                 'qq-suite', 'official-matching-suite'):
        log = (EVIDENCE / (stem + '.log')).read_text()
        match = re.search(r'Ran (\d+) tests? in [\d.]+s\s+OK(?: \(skipped=(\d+)\))?', log)
        require(match, 'missing suite receipt ' + stem)
        checks[stem] = {'total': int(match[1]), 'skipped': int(match[2] or 0)}
    for name in ('candidate', 'production'):
        build = (EVIDENCE / ('build-' + name + '-v2.log')).read_text()
        require('2 warnings' in build and 'compiled with' in build, 'missing H5 receipt')
    taro = (EVIDENCE / 'test:taro-v2.log').read_text()
    require('354 passed' in taro, 'frontend suite mismatch')
    checks['taro'] = {'total': 354, 'skipped': 0}
    checks['h5'] = {'builds': 2, 'sizeWarningsPerBuild': 2}
    return checks


def report(tag, pin, official_pin):
    import os
    import time
    m = manifest(tag, pin)
    check_packages(m)
    verify(m, True)
    validate(official_pin)
    verify_runtime(True)
    ready_official(time.time() - 22)
    root = PRIVATE / tag
    release = root / 'web-release-r2'
    active = read(release / 'activation.json')
    window = read(next(release.glob('window-*.json')))
    require(window['errors'] == 0 and window['sameProcesses'] and window['queuesEmpty'] and
            window['maxSeconds'] < 5 and len(window['samples']) >= 10 and window['duration'] >= 60,
            'observation failed')
    require(service_errors(active['before']) == 0, 'service errors')
    require(not list(PRIVATE.rglob('temporary.json')), 'unrevoked sessions')
    services = []
    for unit in (*UNITS, *CAND_UNITS, *BOT_UNITS):
        cwd, env = process(unit)
        profile = CODEX_HOME / (env['WOW_CODEX_PROFILE'] + '.config.toml')
        data = tomllib.loads(profile.read_text())
        require(data['model'] == 'gpt-6.3-astra' and data['model_reasoning_effort'] == 'xhigh'
                and env['WOW_CODEX_RUNTIME_REVISION'] == REVISION
                and Path(env['WOW_CODEX_BIN']).resolve() == CLI / 'bin/codex', 'wrong model in ' + unit)
        services.append(unit)
    recovered = read(RECORD / 'recovery.json')
    previous = read(root / 'web-release/restored.json')
    result = {
        'checkedUTC': instant(time.time()), 'servingVerifiedUTC': instant(active['after']),
        'baseGit': m['baseGit'], 'priorApp': m['base'], 'priorH5': m['oldWeb'],
        'app': m['backend'], 'overlaySha256': m['overlaySha256'], 'overlayFiles': len(m['overlay']),
        'runtimeFiles': len(m['runtime']), 'manifestSha256': pin, 'preflightSha256': digest(release / 'preflight.json'),
        'activatedByFileHash': True, 'pushed': False, 'productionDatabaseMigration': False,
        'model': {'slug': 'gpt-6.3-astra', 'effort': 'xhigh', 'cli': '0.179.0', 'revision': REVISION,
                  'services': services}, 'observation': window, 'sessionsRevoked': True,
        'recovery': {'firstCutoverReverted': True, 'priorWebFilesMatched': previous['files'],
                     'readPreviousPositiveResult': previous['positiveHistoricalResult'],
                     'crossOwnerDenied': previous['crossOwnerDenied'], 'oldReleaseRetained': True},
        'official': {'manifestSha256': official_pin, 'changedFiles': ['codex_adapter.py', 'codex_stdio.py'],
                     'groups': 2, 'tools': False, 'queryOnly': True, 'gatewayReady': True,
                     'webUnchangedDuringBotActivation': read(RECORD / 'activated.json')['webUnchanged'],
                     'restoreTables': recovered['tables'], 'restoreVerified': recovered['verified'],
                     'groupSmokeSent': False}, 'tests': tests(),
        'executors': {f.name: digest(f) for f in sorted(PRIVATE.glob('*.py'))},
    }
    for target in ('production', 'candidate'):
        for k in ('PGPASSWORD', 'PGPASSFILE'):
            os.environ.pop(k, None)
        w = Web(tag, pin, target)
        folder = w.storage
        screens = EVIDENCE / f'browser-{target}-{tag}-1'
        browser = read(screens / 'browser.json')
        require(len(browser) == 6, 'real browser matrix missing')
        result[target] = {'h5': m[target], 'files': len(m[target + 'Files']),
            'filesSha256': digest(EVIDENCE / f'web-{target}-{tag}.sha256'),
            'chat': turns(w, tag, target), 'simc': read(folder / 'simc.json'),
            'pob': read(folder / 'pob.json'), 'browser': browser}
        if target == 'candidate':
            result[target]['firstStageChat'] = turns(w, 'v1', target)
            result[target]['reusedFirstStageJobs'] = True
    name = root / 'release.json'
    safe_json(name, result)
    print('report', digest(name))


if __name__ == '__main__':
    report(*sys.argv[1:])
