"""Verify restoration of the first attempt before another release. Read-only business checks."""
import json
import sys
from pathlib import Path

from accept_web import Web, safe_json
from activate_web import (APP, WEB, SIMC, LAUNCHER, PAIRS, PRIVATE, OLD_SIMC, OLD_SIMC_HASH, OLD_REV,
                          check_packages, idle, manifest, require, verify)


def main(tag, pin):
    m = manifest(tag, pin)
    check_packages(m)
    verify(m, False)
    require(all(idle(db) for db in PAIRS), 'in-flight work')
    root = PRIVATE / tag / 'web-release'
    for unit in [u for pair in PAIRS.values() for u in pair]:
        require((root / (unit + '.retired')).exists(), 'unverified rollback files')
    # Use the existing release's own session contract, with data isolated to the two dedicated smoke owners.
    import accept_web
    accept_web.REVISION = OLD_REV
    accept_web.manifest = lambda *_: {**m, 'backend': m['base'], 'productionFiles': m['oldWebFiles']}
    w = Web(tag, pin, 'production')
    w.storage = root / 'previous-check'
    w.storage.mkdir(exist_ok=True)
    w.fixture = w.storage / 'temporary.json'
    w.static()
    w.issue()
    try:
        runtime = w.api('/simc/runtime')
        require(runtime['runtimeRevision'] == f'simc:managed:{OLD_SIMC}:{OLD_SIMC_HASH}', 'wrong SimC revision')
        owner = json.loads(w.fixture.read_bytes())['sessions']['A']['owner']
        with w.connect() as c:
            item = c.execute("""SELECT id FROM simc.simulation_jobs WHERE user_id=%s AND status='succeeded'
                AND runtime_revision=%s ORDER BY created_at DESC LIMIT 1""", (owner, runtime['runtimeRevision'])).fetchone()
        require(item, 'no verified old smoke result')
        job = '/simc/jobs/' + str(item[0])
        result = w.api(job + '?view=workbench&scenarioVersion=4&reportLocale=zhCN')
        require(result['status'] == 'succeeded' and result['result']['metricValue'] > 0, 'prior result unavailable')
        w.api(job, who='B', expected=(404,))
        for game in ('wow', 'poe2'):
            w.api('/chat/conversations?game=' + game)
        print('previous result positive, account isolation, dual conversation and PoB history verified')
    finally:
        w.revoke()
    safe_json(root / 'restored.json', {'preflight': True, 'files': len(m['oldWebFiles']),
              'oldSimc': OLD_SIMC, 'positiveHistoricalResult': True, 'crossOwnerDenied': True, 'sessionsRevoked': True,
              'pointers': [str(p.resolve()) for p in (APP, WEB, SIMC, LAUNCHER)]})


if __name__ == '__main__':
    main(*sys.argv[1:])
