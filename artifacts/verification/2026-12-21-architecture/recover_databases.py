"""Root-only backup, restoration and forward migration. Never restore into a serving database."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import subprocess

from release_common import atomic, digest, require

BIN = Path('/usr/lib/postgresql/16/bin')
RUNTIME = '/opt/chickenbro-runtime/bin/python'
PORT = '55442'
MIGRATION = '0022_poe2_worker_reliability'
DB = {'production': 'chickenbro_prod', 'candidate': 'chickenbro_poe2_candidate',
      'qqbot': 'chickenbro_qq_official_candidate'}

# Both the dump and the full logical comparison use one exported MVCC snapshot.
# Only hashes and aggregate counts are retained beside the private backups.
SNAPSHOT = r"""
import hashlib, json, psycopg, re, subprocess, sys
db, host, port, mode = sys.argv[1:]
with psycopg.connect(dbname=db, host=host, port=port) as con:
    con.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    con.execute("SET LOCAL TIME ZONE 'UTC'")
    assert con.execute("SELECT current_database()=%s AND inet_server_addr() IS NULL", (db,)).fetchone()[0]
    if mode == 'restored':
        assert con.execute("SHOW listen_addresses").fetchone()[0] == ''
    names = [r[0] for r in con.execute("SELECT schemaname||'.'||tablename FROM pg_tables "
                "WHERE schemaname NOT IN ('pg_catalog','information_schema') ORDER BY 1")]
    assert 'identity.users' in names and 'chat.agent_runs' in names and len(names) >= 20
    assert all(re.fullmatch('[a-z_][a-z_0-9]*[.][a-z_][a-z_0-9]*', name) for name in names)
    state = []
    for name in names:
        row = con.execute(f"SELECT count(*),md5(coalesce(string_agg(h,'' ORDER BY h),'')) "
                          f"FROM (SELECT md5(to_jsonb(t)::text) AS h FROM {name} t) s").fetchone()
        state.append((name, *row))
    print(json.dumps([len(names),hashlib.sha256(json.dumps(state).encode()).hexdigest()]), flush=True)
    if mode == 'dump':
        anchor = con.execute('SELECT pg_export_snapshot()').fetchone()[0]
        subprocess.run(['/usr/lib/postgresql/16/bin/pg_dump','-h',host,'-p',port,'-d',db,
                        '--snapshot',anchor,'-Fc'],check=True)
"""

APPLY = r"""
import sys
from pathlib import Path
import psycopg
root, db, host, port, migration = sys.argv[1:]
sys.path.insert(0, root)
from server.migrations.product.apply import apply_product_migrations
directory = Path(root) / 'server/migrations/product'
expected = {file.stem for file in directory.glob('[0-9][0-9][0-9][0-9]_*.sql')}
with psycopg.connect(dbname=db,host=host,port=port,autocommit=True) as con, con.transaction():
    assert con.execute('SELECT current_database()=%s AND inet_server_addr() IS NULL', (db,)).fetchone()[0]
    assert not con.execute("SELECT to_regnamespace('qq_channel') IS NOT NULL").fetchone()[0]
    con.execute("SET LOCAL lock_timeout='5s'")
    con.execute("SET LOCAL statement_timeout='25s'")
    con.execute("LOCK TABLE ops.schema_migrations IN SHARE ROW EXCLUSIVE MODE")
    done = {r[0] for r in con.execute("SELECT id FROM ops.schema_migrations")}
    assert expected - done in ({migration},set()) and not done - expected
    if migration not in done:
        assert con.execute("SELECT to_regclass('poe2.job_replays') IS NULL "
            "AND to_regclass('poe2.build_import_requests') IS NULL AND NOT EXISTS "
            "(SELECT 1 FROM information_schema.columns WHERE table_schema='poe2' "
            "AND table_name='jobs' AND column_name='retry_at')").fetchone()[0]
    applied = apply_product_migrations(con,directory)
    assert applied == (() if migration in done else (migration,))
    assert apply_product_migrations(con,directory) == ()
    assert con.execute("SELECT has_table_privilege('wow_app','poe2.job_replays','INSERT') AND "
        "has_table_privilege('wow_app','poe2.build_import_requests','UPDATE')").fetchone()[0]
    con.execute("SELECT retry_at FROM poe2.jobs LIMIT 0")
    print(len(applied))
"""


def postgres(*args, data=None):
    result = subprocess.run(['runuser', '-u', 'postgres', '--', *map(str, args)], cwd='/',
                            input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={'PATH': '/usr/sbin:/usr/bin:/bin', 'LANG': 'C.UTF-8'})
    if result.returncode:
        # Do not put DSNs, statements, row contents or provider responses in release logs.
        codes = re.findall(rb'(?:ERROR|FATAL|PANIC|WARNING|AssertionError|[a-zA-Z]+Error):', result.stderr)
        raise RuntimeError(f'{Path(args[0]).name} failed, {len(codes)} private diagnostics withheld')
    return result.stdout


def migrate(target, backend, *, socket='/var/run/postgresql', port='5432'):
    require(target in ('candidate', 'production'), 'official DB must never receive Web migrations')
    if port == '5432':
        require(socket == '/var/run/postgresql', 'unexpected live socket')
    else:
        require(port == PORT and str(socket).startswith('/var/lib/postgresql/chb-arch-'), 'unexpected recovery target')
    return int(postgres(RUNTIME, '-I', '-B', '-c', APPLY, backend, DB[target], socket, port, MIGRATION))


def recovery(folder, backend, label):
    require(re.fullmatch('[a-z0-9-]{1,34}', label), 'invalid recovery label')
    pgroot = Path('/var/lib/postgresql') / ('chb-arch-' + label)
    pgroot.mkdir(mode=0o700)
    pg = pwd.getpwnam('postgres')
    os.chown(pgroot, pg.pw_uid, pg.pw_gid)
    folder.mkdir(mode=0o700)
    postgres(BIN / 'initdb', '-D', pgroot, '--auth-local=peer', '--auth-host=reject',
             '--locale=en_US.UTF-8', '--no-instructions', '-E', 'UTF8')
    opts = (f"-k {pgroot} -p {PORT} -c listen_addresses='' -c unix_socket_permissions=0700 "
            "-c shared_buffers=32MB -c max_connections=14")
    postgres(BIN / 'pg_ctl', '-D', pgroot, '-l', pgroot / 'restore.log', '-o', opts, '-w', 'start')
    record = {}
    try:
        endpoint = ['-h', pgroot, '-p', PORT]
        postgres(BIN / 'psql', *endpoint, '-XAt', '-v', 'ON_ERROR_STOP=1', '-d', 'postgres',
                 '-c', 'CREATE ROLE wow_app NOLOGIN; CREATE ROLE wow_migrator NOLOGIN;')
        for target, database in DB.items():
            before, dump = postgres(RUNTIME, '-I', '-B', '-c', SNAPSHOT, database, '/var/run/postgresql',
                                    '5432', 'dump').split(b'\n', 1)
            path = folder / (target + '.dump')
            require(dump.startswith(b'PGDMP') and not path.exists(), 'backup unavailable')
            atomic(path, dump)
            require(digest(path) == hashlib.sha256(dump).hexdigest(), 'backup changed')
            postgres(BIN / 'createdb', *endpoint, database)
            postgres(BIN / 'pg_restore', *endpoint, '-d', database, '--no-owner', '--no-acl',
                     '--single-transaction', data=path.read_bytes())
            after = postgres(RUNTIME, '-I', '-B', '-c', SNAPSHOT, database, pgroot, PORT, 'restored')
            require(json.loads(after) == json.loads(before), 'logical recovery mismatch for ' + target)
            tables, fingerprint = json.loads(after)
            applied = 0
            if target != 'qqbot':
                applied = migrate(target, backend, socket=pgroot, port=PORT)
                require(applied == 1, 'expected exactly one new Web migration in restored DB')
            record[target] = {'tables': tables, 'contentDigest': fingerprint, 'sha256': digest(path),
                              'verified': True, 'migrations': applied}
            print(target, 'verified tables', tables, 'migration count', applied, flush=True)
    finally:
        postgres(BIN / 'pg_ctl', '-D', pgroot, '-m', 'fast', '-w', 'stop')
    require(not (pgroot / 'postmaster.pid').exists(), 'restore cluster still active')
    atomic(folder / 'verified.json', json.dumps({'databases': record, 'stopped': True}).encode())
    return record
