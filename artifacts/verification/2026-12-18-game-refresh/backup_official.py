"""Recover the official DB into a stopped, socket-only, private PostgreSQL cluster."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys

from stage_official import DB, RECORD, RESTORE, check_channel
from release_common import atomic, digest, query, require

BIN = Path('/usr/lib/postgresql/16/bin')
CLUSTER = Path('/var/lib/postgresql/chickenbro-official-restore-20261218')
PORT = '55439'


def pg(cmd, *args, data=None):
    run = subprocess.run(['runuser', '-u', 'postgres', '--', str(BIN / cmd), *args], input=data, cwd='/',
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if run.returncode:
        codes = re.findall(rb'(?:ERROR|FATAL|DETAIL|PANIC|WARNING):', run.stderr)
        raise RuntimeError(f'{cmd} failed code {run.returncode}, {len(codes)} diagnostics withheld')
    return run.stdout


def recovered(sql):
    return pg('psql', '-h', str(CLUSTER), '-p', PORT, '-XAt', '-v', 'ON_ERROR_STOP=1',
              '-d', RESTORE, '-c', sql).decode().strip()


def contents(call):
    tables = call("SELECT schemaname||'.'||tablename FROM pg_tables WHERE schemaname NOT IN "
                  "('pg_catalog','information_schema') ORDER BY 1").splitlines()
    require(len(tables) >= 39 and 'qq_channel.official_queries' in tables, 'unexpected official schema')
    require(all(re.fullmatch('[a-z_][a-z_0-9]*[.][a-z_][a-z_0-9]*', t) for t in tables), 'unexpected table')
    counts = call(' UNION ALL '.join(f"""SELECT '{t}',count(*),
        md5(coalesce(string_agg(md5(to_jsonb(x)::text),'' ORDER BY md5(to_jsonb(x)::text)),'')) FROM {t} x"""
                                     for t in tables))
    require(len(counts.splitlines()) == len(tables), 'missing tables')
    return len(tables), hashlib.sha256('\n'.join(sorted(counts.splitlines())).encode()).hexdigest()


def main(pin):
    os.umask(0o077)
    require(digest(RECORD / 'manifest.json') == pin, 'wrong official manifest')
    check_channel()
    source = lambda sql: query(DB, sql)
    before = contents(source)
    path = RECORD / 'before.dump'
    require(not path.exists() and not CLUSTER.exists(), 'existing recovery data')
    dump = pg('pg_dump', '-Fc', '-d', DB)
    require(dump.startswith(b'PGDMP'), 'dump failed')
    atomic(path, dump)
    require(contents(source) == before, 'database changed during backup')
    CLUSTER.mkdir(mode=0o700)
    user = pwd.getpwnam('postgres')
    os.chown(CLUSTER, user.pw_uid, user.pw_gid)
    pg('initdb', '-D', str(CLUSTER), '--auth-local=peer', '--auth-host=reject',
       '--no-instructions', '--locale=en_US.UTF-8', '-E', 'UTF8')
    args = (f"-k {CLUSTER} -p {PORT} -c listen_addresses='' -c unix_socket_permissions=0700 "
            "-c shared_buffers=32MB -c max_connections=12")
    pg('pg_ctl', '-D', str(CLUSTER), '-l', str(CLUSTER / 'recovery.log'), '-o', args, '-w', 'start')
    try:
        pg('createdb', '-h', str(CLUSTER), '-p', PORT, RESTORE)
        require(recovered('SELECT current_database()') == RESTORE and recovered('SHOW listen_addresses') == '',
                'wrong restore target')
        pg('pg_restore', '-h', str(CLUSTER), '-p', PORT, '-d', RESTORE, '--no-owner', '--no-acl',
           '--single-transaction', data=path.read_bytes())
        require(contents(recovered) == before, 'recovery mismatch')
    finally:
        pg('pg_ctl', '-D', str(CLUSTER), '-m', 'fast', '-w', 'stop')
    require(not (CLUSTER / 'postmaster.pid').exists(), 'restore cluster still running')
    atomic(RECORD / 'recovery.json', json.dumps({'sha256': digest(path), 'tables': before[0],
           'recordsHash': before[1], 'database': RESTORE, 'verified': True, 'stopped': True}).encode())
    print('official database restored and matched', before[0], 'tables, offline copy stopped')


if __name__ == '__main__':
    main(*sys.argv[1:])
