"""Common checks for the December 18 release. Execute from the private, verified copy."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import tomllib
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

from stage_release import PRIVATE, digest, inventory, require

CODEX_HOME = Path('/home/ubuntu/.codex')
CLI = CODEX_HOME / 'packages/standalone/releases/0.179.0-x86_64-unknown-linux-musl'
CLI_HASH = 'edfc602904a8b44824d8741ee1c38574ba880734157e17181de72aa56deac316'
REVISION = 'codex:sha256:' + CLI_HASH
REV_ENV = Path('/etc/chickenbro-codex-20261218.env')
REV_BODY = 'WOW_CODEX_RUNTIME_REVISION=' + REVISION + '\n'
SIMC_HASH = '744eae235e213207513a6915f43b3d4519324b218c88b1c35f2146b5a8ca7755'
SYSTEMD = Path('/etc/systemd/system')
HTTP = build_opener(ProxyHandler({}))


def manifest(tag, pin):
    require(re.fullmatch('v[1-9][0-9]*', tag), 'invalid tag')
    path = PRIVATE / tag / 'manifest.json'
    require(digest(path) == pin, 'manifest changed')
    record = json.loads(path.read_bytes())
    require(record['tag'] == tag and inventory(Path(record['backend']), True) == record['runtime'],
            'backend changed')
    require(digest(CLI / 'bin/codex') == CLI_HASH, 'unexpected CLI')
    return record


def service(*args):
    subprocess.run(['systemctl', *args], check=True)


def show(unit, field):
    return subprocess.check_output(['systemctl', 'show', unit, '-p', field, '--value'], text=True).strip()


def pid(unit):
    result = int(show(unit, 'MainPID'))
    require(result > 1 and show(unit, 'ActiveState') == 'active', 'service inactive: ' + unit)
    return result


def process(unit):
    folder = Path('/proc') / str(pid(unit))
    env = dict(e.split('=', 1) for e in (folder / 'environ').read_bytes().decode().split('\0') if '=' in e)
    return (folder / 'cwd').resolve(strict=True), env


def database(env):
    return urlsplit(env['WOW_DATABASE_URL']).path.removeprefix('/')


def query(db, sql):
    require(re.fullmatch(r'chickenbro_[a-z_0-9]+', db), 'unexpected database')
    return subprocess.check_output(['runuser', '-u', 'postgres', '--', 'psql', '-XAt', '-v', 'ON_ERROR_STOP=1',
                                    '-d', db, '-c', sql], text=True, cwd='/').strip()


def empty(db):
    tables = ['chat.agent_runs', 'chat.executions', 'ops.job_queue', 'simc.simulation_jobs',
              'poe2.jobs', 'poe2.character_imports']
    gates = []
    for table in tables:
        column = 'stage' if table == 'chat.executions' else 'status'
        condition = "NOT IN ('succeeded','failed','cancelled')"
        if table == 'poe2.character_imports':
            condition = "IN ('queued','fetching','mapping','validating')"
        gates.append(f"SELECT count(*) n FROM {table} WHERE {column} {condition}")
    return query(db, 'SELECT sum(n) FROM (' + ' UNION ALL '.join(gates) + ') q') == '0'


def drain(db, check=empty, timeout=120):
    end = time.monotonic() + timeout
    while not check(db):
        require(time.monotonic() < end, 'active work in ' + db)
        time.sleep(3)


def stop_pair(units, db, check=empty):
    drain(db, check)
    # Stop ingress first. Wait for any work submitted concurrently before stopping consumers.
    service('stop', units[0])
    try:
        drain(db, check)
        service('stop', *units[1:])
        require(check(db), 'work appeared during stop')
    except BaseException:
        service('start', *units)
        raise


def ready(port, partial=False, timeout=120):
    end = time.monotonic() + timeout
    bad = []
    while time.monotonic() < end:
        try:
            with HTTP.open(f'http://127.0.0.1:{port}/api/v2/health/readiness', timeout=15) as response:
                body = json.load(response)
            components = body['components']
            bad = [k for k, v in components.items() if v['status'] != 'ready' and not (partial and k == 'qq_connect')]
            if (not bad and body['status'] in (('ready', 'partial') if partial else ('ready',)) and
                    {'database', 'worker', 'codex', 'simc'} <= components.keys()):
                return body['status']
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(2)
    raise RuntimeError('readiness failed on port ' + str(port) + ' ' + str(bad))


def dropin(unit):
    return SYSTEMD / (unit + '.service.d') / 'zzz-refresh-20261218.conf'


def atomic(path, data, mode=0o600, owner=(0, 0)):
    require(not path.is_symlink(), 'refuse symlink')
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(data)
        os.fchown(out.fileno(), *owner)
        os.fchmod(out.fileno(), mode)
        os.fsync(out.fileno())
    os.replace(out.name, path)


def replace_profile(path, backup):
    require(path.is_file() and not path.is_symlink(), 'bad profile')
    old = path.read_bytes()
    require(not backup.exists(), 'profile backup exists')
    model = b'model = "gpt-6-astra"'
    require(old.count(model) == 1, 'unexpected profile')
    updated = old.replace(model, b'model = "gpt-6.3-astra"')
    settings = tomllib.loads(updated.decode())
    require(settings['model'] == 'gpt-6.3-astra' and settings['model_reasoning_effort'] == 'xhigh',
            'reasoning setting mismatch')
    meta = path.stat()
    atomic(backup, old)
    require(path.read_bytes() == old, 'concurrent profile change')
    atomic(path, updated, owner=(meta.st_uid, meta.st_gid))


def restore_profile(path, backup):
    old = backup.read_bytes()
    require(path.read_bytes() == old.replace(b'model = "gpt-6-astra"', b'model = "gpt-6.3-astra"'),
            'profile changed since activation')
    meta = path.stat()
    atomic(path, old, owner=(meta.st_uid, meta.st_gid))


def retired(path, data, backup):
    require(not path.is_symlink() and path.read_bytes() == data and not backup.exists(), 'concurrent file change')
    os.rename(path, backup)
