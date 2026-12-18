"""Bounded and reversible app, H5, PoB, SimC and model cutover. Requires both host release locks."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
import time
import tomllib

from release_common import (CLI, CLI_HASH, CODEX_HOME, PRIVATE, REV_BODY, REV_ENV, REVISION, SIMC_HASH,
                            atomic, database, digest, drain, dropin, empty, inventory, manifest, pid, process,
                            query, ready, require, retired, service, show, stop_pair)
from stage_release import BASE, OLD_WEB
from stage_official import ready_official
from activate_candidate import verify as candidate_verify

APP = Path('/opt/chickenbro')
WEB = Path('/var/www/chickenbro-web/current')
SIMC = Path('/opt/wow-simc/current')
MARKER = SIMC.parent / '.commit'
LAUNCHER = CODEX_HOME / 'packages/standalone/current'
OLD_CLI = LAUNCHER.parent / 'releases/0.156.1-x86_64-unknown-linux-musl'
PREV_HASH = '0b2e9301d6100dddda3b9d5c80ebaeaa3a2f1962388f2f36f6b96a9f08b1f33f'
OLD_REV = 'codex:sha256:' + PREV_HASH
OLD_SIMC = '76f8118cf3f7f41dad20708e8328e1f4ab2deebc'
NEW_SIMC = '5f60698efee2d4fa245d35ddf6c5bb450e71667c'
OLD_SIMC_HASH = '225703cc73083e60f318e532ecd18039dce7a2e8e7f1c232c238f9cb76a6946b'
PROFILES = [CODEX_HOME / name for name in ('chickenbro-production.config.toml', 'chickenbro-native.config.toml',
                                        'config.toml')]
POE_ENV = Path('/etc/chickenbro-poe2-20261218.env')
POB = '/opt/chickenbro-poe2-runtime/3d6df1a6'
ARCHIVE = '/opt/chickenbro-poe2-runtime/7d6f530c'
LIB = POB + '/root/usr/lib/x86_64-linux-gnu'
POE = {'POE2_POB_ROOT': POB + '/pob', 'POE2_LUAJIT': POB + '/root/usr/bin/luajit-new',
       'POE2_LD_LIBRARY_PATH': LIB, 'POE2_LUA_CPATH': LIB + '/lua/5.1/?.so;;',
       'POE2_LUA_PATH': POB + '/pob/runtime/lua/?.lua;' + POB + '/pob/runtime/lua/?/init.lua;;',
       'POE2_ENGINE_VERSION': 'v0.26.0@3d6df1a6600976d50131baa5698e606f31e51db5',
       'POE2_LEGACY_RUNTIME_ROOT': ARCHIVE}
POE_BODY = ''.join(f'{k}="{v}"\n' for k, v in POE.items()).encode()
PROD = 'chickenbro_prod'
TEST = 'chickenbro_test'
QQ = 'chickenbro_qq_candidate_20260909'
PAIRS = {TEST: ('chickenbro-test-api', 'chickenbro-test-worker'),
         QQ: ('chickenbro-qq-candidate-api', 'chickenbro-qq-candidate-worker'),
         PROD: ('chickenbro-api', 'chickenbro-worker')}
OTHER_CWD = {
    'chickenbro-test-api': '/opt/chickenbro-test/releases/d94646b6e97a4c84a3ac2af859d095d5c23cc007',
    'chickenbro-test-worker': '/opt/chickenbro-test/releases/d94646b6e97a4c84a3ac2af859d095d5c23cc007',
    'chickenbro-qq-candidate-api': '/opt/chickenbro-releases/qq-a89dc8a334d892a826e80fcb2e1decdeadbdee47',
    'chickenbro-qq-candidate-worker': '/opt/chickenbro-releases/qq-7a893c383d09f1a3a46e2d5cea66309bf7a74cff',
}
UNITS = tuple(u for pair in PAIRS.values() for u in pair)
PORTS = {PROD: 8790, TEST: 8792, QQ: 8794}


def idle(db):
    if db == PROD:
        return empty(db)
    return query(db, """SELECT count(*) FROM
        (SELECT status FROM ops.job_queue UNION ALL SELECT status FROM chat.agent_runs
         UNION ALL SELECT status FROM simc.simulation_jobs) q
         WHERE status NOT IN ('succeeded','failed','cancelled')""") == '0'


def config(unit):
    body = f'[Service]\nEnvironmentFile={REV_ENV}\n'
    if unit in PAIRS[PROD]:
        body += f'EnvironmentFile={POE_ENV}\n'
    return body.encode()


def links(m):
    return {APP: (BASE, Path(m['backend'])), WEB: (OLD_WEB, Path(m['production'])),
            SIMC: tuple(SIMC.parent / 'releases' / commit for commit in (OLD_SIMC, NEW_SIMC)),
            LAUNCHER: (OLD_CLI, CLI)}


def point(path, src, dst):
    require(path.is_symlink() and Path(os.readlink(path)) == src and dst.is_dir(), 'link drift: ' + str(path))
    meta = path.lstat()
    temporary = path.with_name('.chickenbro-refresh-' + secrets.token_hex(9))
    temporary.symlink_to(dst)
    os.lchown(temporary, meta.st_uid, meta.st_gid)
    require(path.is_symlink() and Path(os.readlink(path)) == src, 'competing link change')
    os.replace(temporary, path)


def new_profile(data):
    old = b'model = "gpt-6-astra"'
    require(data.count(old) == 1, 'unexpected prior profile')
    result = data.replace(old, b'model = "gpt-6.3-astra"')
    values = tomllib.loads(result.decode())
    require(values['model'] == 'gpt-6.3-astra' and values['model_reasoning_effort'] == 'xhigh',
            'unexpected profile effort')
    return result


def update_profile(path, src, dst):
    require(not path.is_symlink() and path.read_bytes() == src, 'profile changed')
    owner = path.stat()
    atomic(path, dst, owner=(owner.st_uid, owner.st_gid))


def check_packages(m):
    require(inventory(BASE, True) == m['baseFiles'] and inventory(OLD_WEB) == m['oldWebFiles']
            and inventory(Path(m['production'])) == m['productionFiles'], 'release package changed')
    require(digest(OLD_CLI / 'bin/codex') == PREV_HASH and REV_ENV.read_text() == REV_BODY, 'CLI drift')
    for name, sha in ((OLD_SIMC, OLD_SIMC_HASH), (NEW_SIMC, SIMC_HASH)):
        binary = SIMC.parent / 'releases' / name / 'simc'
        require(digest(binary) == sha and (binary.parent / '.commit').read_text().strip() == name
                and (binary.parent / 'binary.sha256').read_text().strip() == sha, 'SimC package drift')
    require(digest(Path(POE['POE2_LUAJIT'])) == '32f5a5f64e34bb9aeeed2ef695321b1422dbcd2b8611fe7b8929f6bd12978282'
            and digest(Path(ARCHIVE + '/root/usr/bin/luajit')) ==
            '0a700d653c9f38b8bfbc732707815b2833eb65b2c9af5d4f7eb706278f0859ed', 'LuaJIT drift')
    require(show('chickenbro-simc-runtime-update', 'ActiveState') == 'inactive', 'engine updater active')


def wait_for_role(unit, role, timeout=30):
    # The isolated login wrapper inherits the parent environment and replaces
    # it with the test DB only on execv. A systemd start alone precedes execv.
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = int(show(unit, 'MainPID'))
        if current > 1:
            try:
                args = (Path('/proc') / str(current) / 'cmdline').read_bytes().split(b'\0')
            except FileNotFoundError:
                args = []
            if role in args and pid(unit) == current:
                return current
        time.sleep(.25)
    raise RuntimeError('service has not entered its application role: ' + unit)


def verify(m, new, check_health=True):
    for path, candidates in links(m).items():
        require(path.is_symlink() and Path(os.readlink(path)) == candidates[int(new)], 'wrong link ' + str(path))
    require(MARKER.read_text().strip() == (NEW_SIMC if new else OLD_SIMC), 'wrong SimC marker')
    require(Path('/usr/local/bin/codex').resolve() == (CLI if new else OLD_CLI) / 'bin/codex', 'CLI link mismatch')
    if new:
        require(POE_ENV.read_bytes() == POE_BODY, 'PoB environment file changed')
    else:
        require(not POE_ENV.exists(), 'conflicting PoB environment file')
    for db, units in PAIRS.items():
        if check_health:
            ready(PORTS[db])
        for unit, role in zip(units, (b'server.app.main:app', b'server.app.worker.main')):
            if new:
                require(dropin(unit).read_bytes() == config(unit), 'wrong service override')
            else:
                require(not dropin(unit).exists() and dropin(unit).parent.is_dir(), 'unexpected drop-in')
            launched = wait_for_role(unit, role)
            cwd, env = process(unit)
            require(launched == pid(unit), 'process changed while checking ' + unit)
            require(database(env) == db and env['WOW_CODEX_PROFILE'] == 'chickenbro-production'
                    and env['WOW_CODEX_BIN'] == '/usr/local/bin/codex'
                    and env['WOW_CODEX_RUNTIME_REVISION'] == (REVISION if new else OLD_REV),
                    'incorrect DB or model revision ' + unit)
            if db == PROD:
                require(cwd == APP.resolve() and env['PYTHONPATH'] == str(APP)
                        and env['WOW_SIMC_COMPILER_REVISION'] == 'chickenbro-simc-compiler-v6'
                        and env['WOW_SIMC_SUPPORTED_SPECS'] == 'all'
                        and env['POE2_ENGINE_LOCK'] == '/var/lib/chickenbro/poe2-engine.lock', 'Web runtime drift')
                if new:
                    require(all(env.get(k) == v for k, v in POE.items()), 'PoB binding mismatch')
                else:
                    require(env.get('POE2_POB_ROOT') == ARCHIVE + '/pob', 'previous PoB missing')
            else:
                require(str(cwd) == OTHER_CWD[unit], 'unexpected secondary app revision')
    for profile in PROFILES:
        values = tomllib.loads(profile.read_text())
        require(values['model'] == ('gpt-6.3-astra' if new else 'gpt-6-astra')
                and values['model_reasoning_effort'] == 'xhigh', 'profile mismatch')
    if check_health:
        ready_official(time.time() - 22)


def service_files():
    # Bind inherited config without emitting any credential or copying service secrets to a report.
    records = {}
    for unit in UNITS:
        files = [Path(show(unit, 'FragmentPath'))] + [Path(p) for p in show(unit, 'DropInPaths').split()
                                                     if p != str(dropin(unit))]
        for path in files:
            records[str(path)] = digest(path)
    return records


def prepare(m, root):
    require(digest(root.parent / 'web-release/restored.json') ==
            'a579579b705915122ce76bf4d678b6c0a1f9f6cd6d428c99b9017359952be7c4', 'previous recovery unverified')
    check_packages(m)
    verify(m, False)
    candidate_verify(m)
    for db in PAIRS:
        drain(db, idle)
    root.mkdir(mode=0o700)
    for profile in PROFILES:
        data = profile.read_bytes()
        new_profile(data)
        atomic(root / profile.name, data)
    atomic(root / 'simc.commit', MARKER.read_bytes())
    shutil.copytree(BASE, root / 'backend', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    shutil.copytree(OLD_WEB, root / 'web')
    require(inventory(root / 'backend', True) == m['baseFiles'] and inventory(root / 'web') == m['oldWebFiles'],
            'private recovery files differ')
    records = {'release': m['overlaySha256'], 'profiles': {p.name: digest(root / p.name) for p in PROFILES},
               'serviceFiles': service_files(), 'previousLinks': {str(p): str(src) for p, (src, _) in links(m).items()},
               'marker': digest(root / 'simc.commit'), 'script': digest(Path(__file__))}
    atomic(root / 'preflight.json', json.dumps(records, sort_keys=True).encode())
    print('verified recovery files, inactive queues, preflight', digest(root / 'preflight.json'), flush=True)


def guard(m, root, pin, new):
    record = root / 'preflight.json'
    require(digest(record) == pin, 'changed preflight')
    backup = json.loads(record.read_bytes())
    require(backup['release'] == m['overlaySha256'] and backup['script'] == digest(Path(__file__))
            and service_files() == backup['serviceFiles'], 'release or services changed')
    check_packages(m)
    require(inventory(root / 'backend', True) == m['baseFiles'] and inventory(root / 'web') == m['oldWebFiles']
            and digest(root / 'simc.commit') == backup['marker'], 'rollback files damaged')
    for profile in PROFILES:
        source = root / profile.name
        require(digest(source) == backup['profiles'][profile.name], 'backup changed')
        expected = new_profile(source.read_bytes()) if new else source.read_bytes()
        require(profile.read_bytes() == expected, 'profile drift')
    verify(m, new, check_health=not new)
    if not new:
        candidate_verify(m)
        require(not (root / 'activation.json').exists(), 'already activated')
    for db in PAIRS:
        drain(db, idle)


def halt():
    for db in PAIRS:
        drain(db, idle)
    stopped = []
    try:
        for db, pair in PAIRS.items():
            stop_pair(pair, db, idle)
            stopped.extend(pair)
    except BaseException:
        if stopped:
            service('start', *stopped)
        raise


def start():
    service('daemon-reload')
    service('start', *PAIRS[PROD])
    ready(8790)
    service('start', *PAIRS[TEST], *PAIRS[QQ])


def activate(m, root, pin, rollback=False):
    guard(m, root, pin, rollback)
    ls = links(m)
    installed = set(UNITS) if rollback else set()
    moved = set(ls) if rollback else set()
    profiles = set(PROFILES) if rollback else set()
    marker = poe = recover = rollback
    started = False
    before = time.time()
    print('draining services, under both locks', flush=True)
    halt()
    try:
        if not rollback:
            for db in PAIRS:
                require(idle(db), 'new work after drain')
            atomic(POE_ENV, POE_BODY)
            poe = True
            for unit in UNITS:
                atomic(dropin(unit), config(unit), 0o644)
                installed.add(unit)
            for path in (APP, SIMC):
                point(path, *ls[path])
                moved.add(path)
            require(MARKER.read_bytes() == (root / 'simc.commit').read_bytes(), 'engine switch conflict')
            atomic(MARKER, (NEW_SIMC + '\n').encode(), 0o644)
            marker = True
            for path in PROFILES:
                previous = (root / path.name).read_bytes()
                update_profile(path, previous, new_profile(previous))
                profiles.add(path)
            point(LAUNCHER, *ls[LAUNCHER])
            moved.add(LAUNCHER)
            started = True
            start()
            point(WEB, *ls[WEB])
            moved.add(WEB)
            print('new Web serving', round(time.time() - before, 2), 's after drain began', flush=True)
            verify(m, True)
            record = {'release': m['overlaySha256'], 'before': before, 'after': time.time(),
                      'pids': {u: pid(u) for u in UNITS}, 'starts': {u: show(u, 'NRestarts') for u in UNITS},
                      'model': 'gpt-6.3-astra', 'effort': 'xhigh', 'revision': REVISION}
            atomic(root / 'activation.json', json.dumps(record).encode())
            print('confirmed all six Web processes, CLI, model profiles and SimC/PoB, official heartbeat', flush=True)
    except BaseException:
        if started:
            halt()
        recover = True
        raise
    finally:
        if recover:
            for path in (WEB, LAUNCHER, SIMC, APP):
                if path in moved:
                    point(path, *reversed(ls[path]))
            if marker:
                require(MARKER.read_text().strip() == NEW_SIMC, 'cannot revert a concurrent SimC change')
                atomic(MARKER, (root / 'simc.commit').read_bytes(), 0o644)
            for path in profiles:
                previous = (root / path.name).read_bytes()
                update_profile(path, new_profile(previous), previous)
            for unit in installed:
                retired(dropin(unit), config(unit), root / (unit + '.retired'))
            if poe:
                retired(POE_ENV, POE_BODY, root / 'poe.retired')
            start()
            verify(m, False)
            atomic(root / 'restored.json', json.dumps({'restoredAt': time.time()}).encode())
            print('original service identities and readiness restored', flush=True)


def main(action, tag, release_pin, pin=None):
    os.umask(0o077)
    m = manifest(tag, release_pin)
    root = PRIVATE / tag / 'web-release-r2'
    if action == 'prepare':
        prepare(m, root)
    elif action == 'verify':
        check_packages(m)
        verify(m, True)
        candidate_verify(m)
        print('release identity, ten processes, active model profiles and readiness verified')
    elif action in ('activate', 'rollback'):
        activate(m, root, pin, action == 'rollback')
    else:
        raise ValueError('unknown action')


if __name__ == '__main__':
    main(*sys.argv[1:])
