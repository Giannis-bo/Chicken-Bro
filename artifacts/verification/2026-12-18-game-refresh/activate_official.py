"""Switch only the official bot pair. Preserve both authorized group bindings, queues and Web."""
import json
from pathlib import Path
import sys
import time
import tomllib

from release_common import (CLI, CLI_HASH, CODEX_HOME, REV_ENV, REV_BODY, REVISION, atomic, database, digest,
                            drain, dropin, empty, inventory, pid, process, query, require, retired, service)
from stage_official import (SOURCE, DB, NEXT, RECORD, UNITS,
                            check_channel, ready_official)
from backup_official import CLUSTER

OLD = 'codex:sha256:0b2e9301d6100dddda3b9d5c80ebaeaa3a2f1962388f2f36f6b96a9f08b1f33f'
PROFILE = CODEX_HOME / 'chickenbro-official.config.toml'
PROD = CODEX_HOME / 'chickenbro-production.config.toml'
CONFIG = Path('/etc/chickenbro-qq-official/codex-20261218.env')
BODY = f'WOW_CODEX_BIN={CLI}/bin/codex\nWOW_CODEX_PROFILE=chickenbro-official\n'.encode()
DROP = (f'[Service]\nWorkingDirectory={NEXT}\nEnvironmentFile={REV_ENV}\n'
        f'EnvironmentFile={CONFIG}\n').encode()


def pending():
    return int(query(DB, """SELECT
      (SELECT count(*) FROM qq_channel.inbox WHERE state NOT IN ('done','failed','cancelled'))+
      (SELECT count(*) FROM qq_channel.outbox WHERE state IN ('pending','sending'))+
      (SELECT count(*) FROM qq_channel.official_queries WHERE completed_at IS NULL)"""))


def stop():
    drain(DB, lambda _: not pending() and empty(DB))
    service('stop', UNITS[0])
    try:
        require(not pending(), 'new QQ work')
        service('stop', UNITS[1])
        require(not pending() and empty(DB), 'new official work during drain')
    except BaseException:
        service('start', *UNITS)
        raise


def web():
    root = Path('/var/www/chickenbro-web/current').resolve(strict=True)
    return (pid('chickenbro-api'), pid('chickenbro-worker'), Path('/opt/chickenbro').resolve(strict=True),
            root, inventory(root))


def verify_runtime(new):
    for unit in UNITS:
        cwd, env = process(unit)
        require(cwd == (NEXT if new else SOURCE) and database(env) == DB
                and env['WOW_CODEX_RUNTIME_REVISION'] == (REVISION if new else OLD)
                and env['WOW_CODEX_PROFILE'] == ('chickenbro-official' if new else 'chickenbro-production')
                and env['WOW_WORKER_V2_SCOPE'] == 'qq_official'
                and env['WOW_CODEX_BIN'] == (str(CLI / 'bin/codex') if new else '/usr/local/bin/codex'),
                'unexpected official runtime')


def validate(pin):
    require(digest(RECORD / 'manifest.json') == pin, 'unrecognized release')
    m = json.loads((RECORD / 'manifest.json').read_bytes())
    require(inventory(NEXT) == m['after'] and inventory(SOURCE) == m['before']
            and inventory(RECORD / 'previous') == m['before'], 'bot files changed')
    recovery = json.loads((RECORD / 'recovery.json').read_bytes())
    require(recovery.get('verified') and recovery['sha256'] == digest(RECORD / 'before.dump')
            and (CLUSTER / 'PG_VERSION').is_file() and not (CLUSTER / 'postmaster.pid').exists(),
            'independent restore required')
    check_channel()
    require(digest(CLI / 'bin/codex') == CLI_HASH and REV_ENV.read_text() == REV_BODY, 'CLI revision drift')


def main(action, pin):
    validate(pin)
    if action == 'verify':
        ready_official(time.time() - 22)
        verify_runtime(True)
        require(all(dropin(u).read_bytes() == DROP for u in UNITS) and CONFIG.read_bytes() == BODY and
                digest(PROFILE) == (RECORD / 'profile.sha256').read_text(), 'config drift')
        print('official runtime verified, two groups, query-only, tools off')
        return
    require(action in ('activate', 'rollback'), 'unknown action')
    rollback = action == 'rollback'
    verify_runtime(rollback)
    original_web = web()
    if not rollback:
        require(not PROFILE.exists() and not CONFIG.exists() and not any(dropin(u).exists() for u in UNITS),
                'scope changed')
        before = PROD.read_bytes()
        updated = before.replace(b'model = "gpt-6-astra"', b'model = "gpt-6.3-astra"')
        values = tomllib.loads(updated.decode())
        require(values['model'] == 'gpt-6.3-astra' and values['model_reasoning_effort'] == 'xhigh', 'profile mismatch')
        for unit in UNITS:
            dropin(unit).parent.mkdir(exist_ok=True, mode=0o755)
        require(not (RECORD / 'profile.sha256').exists(), 'repeated release')
    else:
        require(digest(PROFILE) == (RECORD / 'profile.sha256').read_text() and CONFIG.read_bytes() == BODY and
                all(dropin(u).read_bytes() == DROP for u in UNITS), 'cannot revert changed config')
        require(digest(Path('/usr/local/bin/codex')) == OLD.split(':')[-1] and
                tomllib.loads(PROD.read_text())['model'] == 'gpt-6-astra', 'restore Web CLI first')
        updated = PROFILE.read_bytes()
    stop()
    installed = set(UNITS) if rollback else set()
    profile = config = recover = rollback
    started = False
    try:
        if not rollback:
            owner = PROD.stat()
            atomic(PROFILE, updated, owner=(owner.st_uid, owner.st_gid))
            profile = True
            atomic(RECORD / 'profile.sha256', digest(PROFILE).encode())
            atomic(CONFIG, BODY)
            config = True
            for unit in UNITS:
                atomic(dropin(unit), DROP, 0o644)
                installed.add(unit)
            service('daemon-reload')
            since = time.time()
            started = True
            service('start', *UNITS)
            ready_official(since)
            verify_runtime(True)
            require(web() == original_web, 'Web changed during bot rollout')
            atomic(RECORD / 'activated.json', json.dumps({'at': since, 'webUnchanged': True,
                   'webPids': original_web[:2], 'groups': 2, 'queryOnly': True, 'tools': False}).encode())
            print('official activated, fresh gateway heartbeat, two bindings unchanged, query-only, tools off, Web unchanged')
    except BaseException:
        if started:
            stop()
        recover = True
        raise
    finally:
        if recover:
            for unit in installed:
                retired(dropin(unit), DROP, RECORD / (unit + '.retired'))
            if config:
                retired(CONFIG, BODY, RECORD / 'config.retired')
            if profile:
                # Profile is the only file in this scope owned by the runtime account.
                retired(PROFILE, updated, RECORD / 'profile.retired')
            service('daemon-reload')
            since = time.time()
            service('start', *UNITS)
            ready_official(since, OLD)
            verify_runtime(False)
            require(web() == original_web, 'Web changed during rollback')
            print('prior official runtime restored')


if __name__ == '__main__':
    main(*sys.argv[1:])
