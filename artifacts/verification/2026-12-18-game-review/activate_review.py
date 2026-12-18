"""Switch just one Web/API/Worker pair. The prior release and all data remain in place."""
import hashlib
import json
import re
import os
from pathlib import Path
import sys
import time

from stage_review import BASELINE, PARENT, bindings
from review_guard import locks, service_present, stopped, pause, fence, transition
import activate_candidate as candidate
import activate_web as web
from release_common import (HTTP, PRIVATE, REVISION, atomic, database, digest, dropin, empty, inventory, manifest,
                            pid, process, ready, require, service, show)


def release_identity(tag, pin, recovering):
    require(re.fullmatch(r'v[3-9][0-9]*', tag), 'invalid reviewed release')
    if not recovering:
        return manifest(tag, pin)
    # Do not require the damaged application to be healthy in order to replace it.
    raw = (PRIVATE / tag / 'manifest.json').read_bytes()
    require(hashlib.sha256(raw).hexdigest() == pin, 'recovery manifest changed')
    record = json.loads(raw)
    require(record['tag'] == tag, 'wrong tag')
    return record


def check_inputs(tag, pin, recovery_target=None):
    recovering = recovery_target is not None
    prior, proposed = manifest('v5', PARENT), release_identity(tag, pin, recovering)
    require(proposed['parentManifest'] == PARENT and proposed['base'] == prior['backend'],
            'wrong base release')
    if not recovering:
        web.check_packages(manifest('v2', BASELINE))
        require(web.service_files() == proposed['serviceFiles'], 'service configuration changed')
        require(all(digest(Path(path)) == sha for path, sha in proposed['profiles'].items()), 'model profiles changed')
    for target in ((recovery_target,) if recovering else ('candidate', 'production')):
        require(bindings(target) == proposed['bindings'][target], 'service or runtime drift')
        for record in ((prior,) if recovering else (prior, proposed)):
            require(inventory(Path(record[target])) == record[target+'Files'], 'H5 changed')
    require(all(digest(Path(__file__).parent / path) == sha for path, sha in proposed['executors'].items()),
            'release executor changed')
    return prior, proposed


def restore_link(link, old, new):
    require(link.is_symlink(), 'expected managed symlink')
    if Path(os.readlink(link)) == new:
        web.point(link, new, old)
    else:
        require(Path(os.readlink(link)) == old, 'unrecognized release link')


def restore_override(unit, old, new):
    path = dropin(unit)
    require(path.is_file() and not path.is_symlink(), 'missing scoped override')
    current = path.read_bytes()
    if current == candidate.body(new):
        atomic(path, candidate.body(old), 0o644)
    else:
        require(current == candidate.body(old), 'concurrent override change')


def validate_target(target, current, other=None):
    recovering = other is not None
    available = (current, other) if recovering else (current,)
    is_candidate = target == 'candidate'
    units = candidate.UNITS if is_candidate else web.PAIRS[web.PROD]
    db = candidate.DB if is_candidate else web.PROD
    link = candidate.WEB if is_candidate else web.WEB
    require(link.is_symlink() and os.readlink(link) in [m[target] for m in available], 'wrong active H5')
    if not is_candidate:
        require(web.APP.is_symlink() and os.readlink(web.APP) in [m['backend'] for m in available],
                'wrong active Web backend')
    for unit in units:
        expected = [candidate.body(m) for m in available] if is_candidate else [web.config(unit)]
        require(not dropin(unit).is_symlink() and dropin(unit).read_bytes() in expected, 'override drift')
        if service_present(unit, recovering=recovering, allow_retry=recovering):
            cwd, env = process(unit)
            require(str(cwd) in [m['backend'] for m in available] and database(env) == db
                    and env['WOW_CODEX_RUNTIME_REVISION'] == REVISION, 'unexpected running service')
    return {db: units}


def verify(record, target, *, isolated=False):
    # Rollback checks only its target. A secondary test site cannot block recovery.
    if target == 'candidate':
        ready(8796, partial=True)
        candidate.verify(record)
    elif isolated:
        ready(8790)
    else:
        web.verify(record, True)
        candidate.verify(record)
    validate_target(target, record)
    if record['tag'] != 'v2':
        port = 8796 if target == 'candidate' else 8790
        with HTTP.open(f'http://127.0.0.1:{port}/api/v2/health/readiness', timeout=10) as response:
            require(json.load(response)['components']['poe2']['status'] == 'ready', 'both engines required')


def run(action, target, tag, pin, mode='normal'):
    require(target in ('candidate','production'), 'invalid target')
    require(mode == 'normal' or (mode == 'drill' and target == 'candidate'), 'drill on Candidate only')
    require(action in ('preflight','apply','verify','rollback','check-recovery'), 'invalid action')
    rollback = action in ('rollback','check-recovery')
    prior, new = check_inputs(tag, pin, target if rollback else None)
    if action == 'verify':
        verify(new, target)
        return
    is_candidate = target == 'candidate'
    folder = PRIVATE / tag / ('candidate-release' if is_candidate else 'web-release-r2')
    if mode == 'drill':
        folder = PRIVATE / tag / 'candidate-drill'
    if rollback:
        require(folder.is_dir() and digest(folder / 'preflight.json') == (folder / 'preflight.sha256').read_text(),
                'recovery not prepared')
        record = json.loads((folder / 'preflight.json').read_bytes())
        require(record['from'] == PARENT and record['to'] == pin and record['target'] == target, 'wrong recovery identity')
        require(record['mode'] == mode and record['launcher'] == digest(Path(__file__)), 'wrong recovery path')
        pairs = validate_target(target, new, prior)
        if mode == 'drill' and action == 'rollback' and not (folder / 'offline.json').exists():
            # Deliberately exercise recovery from an offline API only on the isolated Candidate.
            require((folder / 'activation.json').is_file() and empty(candidate.DB), 'unsafe drill')
            service('stop', candidate.UNITS[0])
            require(not service_present(candidate.UNITS[0], recovering=True), 'API still active')
            pairs = validate_target(target, new, prior)
            atomic(folder / 'offline.json', json.dumps({'apiStopped': True, 'at': time.time()}).encode())
        if action == 'check-recovery':
            print(target, 'recovery sources, service files and target identities verified')
            return
    else:
        pairs = validate_target(target, prior)
        web.verify(prior, True)
        candidate.verify(prior if is_candidate else new)
        require(all(empty(db) for db in pairs), 'active work before switch')
        if action == 'preflight':
            folder.mkdir(mode=0o700)
            path = folder / 'preflight.json'
            atomic(path, json.dumps({'from':PARENT, 'to':pin, 'target': target,
                   'mode':mode, 'launcher':digest(Path(__file__)), 'at':time.time()},sort_keys=True).encode())
            atomic(folder / 'preflight.sha256',digest(path).encode())
            print(target, 'preflight',digest(path))
            return
        path = folder / 'preflight.json'
        require(digest(path) == (folder / 'preflight.sha256').read_text(), 'preflight changed')
        saved = json.loads(path.read_text())
        require(saved['mode'] == mode and saved['to'] == pin and saved['from'] == PARENT and saved['target'] == target and
                saved['launcher'] == digest(Path(__file__)) and not (folder/'started.json').exists(), 'stale preflight')
    link = candidate.WEB if is_candidate else web.WEB
    previous, proposed = Path(prior[target]), Path(new[target])
    before = time.time()
    units = next(iter(pairs.values()))
    others = [u for u in (*web.UNITS, *candidate.UNITS, 'chickenbro-qq-official', 'chickenbro-qq-official-worker')
              if u not in units]
    unchanged = {} if rollback else {u:pid(u) for u in others}

    def check_bindings():
        require(bindings(target) == new['bindings'][target], 'service environment drift')

    def stop():
        check_bindings()
        return pause(pairs, empty, before_start=check_bindings)

    def safe():
        check_bindings()
        return stopped(pairs, empty)

    def restart():
        if is_candidate:
            service('daemon-reload')
        check_bindings()
        service('start', *units)
        ready(8796 if is_candidate else 8790, partial=is_candidate)
        for unit, role in zip(units, (b'server.app.main:app', b'server.app.worker.main')):
            web.wait_for_role(unit, role)

    def restore():
        restore_link(link, previous, proposed)
        if is_candidate:
            for unit in units:
                restore_override(unit, prior, new)
        else:
            restore_link(web.APP, Path(prior['backend']), Path(new['backend']))
        restart()
        verify(prior, target, isolated=True)
        atomic(folder/'restored.json',json.dumps({'time':time.time(),'manifest':PARENT}).encode())
        print(target, 'previous pair and H5 restored', flush=True)

    def apply():
        atomic(folder/'started.json',json.dumps({'before':before}).encode())
        if is_candidate:
            for unit in units:
                require(dropin(unit).read_bytes() == candidate.body(prior), 'candidate override changed')
                atomic(dropin(unit), candidate.body(new), 0o644)
        else:
            web.point(web.APP, Path(prior['backend']), Path(new['backend']))
        restart()
        web.point(link,previous,proposed)
        verify(new,target)
        require(all(pid(u)==identity for u,identity in unchanged.items()),'unrelated service restarted')
        receipt = {'before':before, 'after':time.time(), 'release':new['overlaySha256'],
                   'pids':{u:pid(u) for u in (*web.UNITS,*candidate.UNITS)},
                   'starts':{u:show(u,'NRestarts') for u in (*web.UNITS,*candidate.UNITS)},
                   'unchanged':len(unchanged),'manifest':pin}
        atomic(folder/'activation.json',json.dumps(receipt).encode())
        print(target,'new application verified, unaffected services',len(unchanged),
              'elapsed',round(receipt['after']-before,3),flush=True)

    if rollback:
        fence(stop, safe)
        restore()
    else:
        transition(stop, safe, apply, restore)


if __name__ == '__main__':
    os.umask(0o077)
    with locks():
        run(*sys.argv[1:])
