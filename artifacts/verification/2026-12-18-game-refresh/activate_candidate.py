"""Deploy a pinned Candidate to the existing isolated listener, retaining its preceding release."""
import ctypes
import os
import sys
from pathlib import Path

from release_common import (CLI, CODEX_HOME, PRIVATE, REV_BODY, REV_ENV, REVISION, SIMC_HASH, atomic, database,
                            digest, dropin, inventory, manifest, process, ready, replace_profile, require,
                            restore_profile, retired, service, stop_pair)

CAND = Path('/opt/chickenbro-candidates/poe2-20260918')
WEB = CAND / 'web'
UNITS = ('chickenbro-poe2-candidate-api', 'chickenbro-poe2-candidate-worker')
DB = 'chickenbro_poe2_candidate'
PROFILE = CODEX_HOME / 'chickenbro-candidate.config.toml'


def exchange(a, b):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(-100, bytes(a), -100, bytes(b), 2):
        raise OSError(ctypes.get_errno(), 'exchange failed')


def body(m):
    return (f"[Service]\nWorkingDirectory={m['backend']}\nEnvironment=PYTHONPATH={m['backend']}\n"
            f"EnvironmentFile={REV_ENV}\n").encode()


def verify(m):
    for unit in UNITS:
        cwd, env = process(unit)
        require(str(cwd) == m['backend'] and database(env) == DB and env['WOW_CODEX_RUNTIME_REVISION'] == REVISION
                and env['WOW_CODEX_BIN'] == str(CLI / 'bin/codex') and env['WOW_CODEX_PROFILE'] == 'chickenbro-candidate'
                and env['POE2_ENGINE_VERSION'].startswith('v0.26.0@3d6df1a6')
                and env['POE2_LEGACY_RUNTIME_ROOT'] == '/opt/chickenbro-poe2-runtime/7d6f530c'
                and env['WOW_SIMC_BIN'] == '/opt/wow-simc/candidate-20261218/simc', 'wrong Candidate process')
    require(WEB.resolve() == Path(m['candidate']), 'web mismatch')
    print('Candidate', m['tag'], ready(8796, partial=True), 'DB/CLI/SimC/PoB verified')


def main(action, tag, pin, *previous):
    m = manifest(tag, pin)
    old = manifest(*previous) if previous else None
    prior = Path(old['backend']) if old else CAND / 'source'
    saved = WEB.with_name('web.before-refresh-20261218-' + tag)
    storage = PRIVATE / tag / 'candidate'
    require(inventory(Path(m['candidate'])) == m['candidateFiles'], 'Candidate assets changed')
    require(digest(Path('/opt/wow-simc/candidate-20261218/simc')) == SIMC_HASH, 'wrong SimC')
    if action == 'verify':
        verify(m)
        return
    require(action in ('activate', 'rollback'), 'invalid action')
    restore = action == 'rollback'
    for unit in UNITS:
        cwd, env = process(unit)
        require(cwd == (Path(m['backend']) if restore else prior) and database(env) == DB,
                'unexpected Candidate source')
        if old or restore:
            require(dropin(unit).read_bytes() == body(m if restore else old), 'drop-in changed')
        else:
            require(not dropin(unit).exists() and not REV_ENV.exists(), 'unexpected drop-in/env')
    if old or restore:
        require(REV_ENV.read_text() == REV_BODY, 'revision changed')
    if restore:
        require(saved.exists() and WEB.resolve() == Path(m['candidate']), 'Candidate rollback drift')
    else:
        require(WEB.resolve() == (Path(old['candidate']) if old else WEB) and not saved.exists(), 'asset drift')
        storage.mkdir(mode=0o700)
        saved.symlink_to(m['candidate'])
    stop_pair(UNITS, DB)
    started = False
    recover = restore
    changed = set(UNITS) if restore else set()
    flipped = profiled = configured = restore
    try:
        if not restore:
            if not old:
                atomic(REV_ENV, REV_BODY.encode())
                configured = True
                replace_profile(PROFILE, storage / 'profile.before')
                profiled = True
            for unit in UNITS:
                atomic(dropin(unit), body(m), 0o644)
                changed.add(unit)
            service('daemon-reload')
            started = True
            service('start', *UNITS)
            ready(8796, partial=True)
            exchange(WEB, saved)
            flipped = True
            verify(m)
            return
    except BaseException:
        if started:
            stop_pair(UNITS, DB)
        recover = True
        raise
    finally:
        if recover:
            if flipped:
                require(WEB.resolve() == Path(m['candidate']), 'candidate web changed')
                exchange(WEB, saved)
            for unit in changed:
                retired(dropin(unit), body(m), storage / (unit + '.retired'))
                if old:
                    atomic(dropin(unit), body(old), 0o644)
            if profiled and not old:
                restore_profile(PROFILE, storage / 'profile.before')
            if configured and not old:
                retired(REV_ENV, REV_BODY.encode(), storage / 'revision.retired')
            service('daemon-reload')
            service('start', *UNITS)
            print('Candidate restored', ready(8796, partial=True))


if __name__ == '__main__':
    main(*sys.argv[1:])
