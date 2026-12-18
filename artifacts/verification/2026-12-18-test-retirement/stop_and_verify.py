import hashlib
import json
import os
from pathlib import Path
import sys

BASE=Path('/var/lib/chickenbro-retire-web-20261218')
if hashlib.sha256((BASE/'preflight.py').read_bytes()).hexdigest()!='91e92625a469446987f0253423b6573ee683b90477df7f751bd1154c3a233ba3':
    raise RuntimeError('preflight code changed')
sys.path.insert(0,str(BASE))
from preflight import *

PIN='37386a79ef310dedfeabfa20acff844154a3aeac7f9e671741553becf89705a8'


def checked():
    check(digest(GUARD)==PIN,'preflight mismatch')
    plan=contents(GUARD)
    check(summary()==plan['retained'],'retained service changed')
    apply('verify')
    paths=[Path(p) for p in plan['paths']]
    check(paths==SOURCES+OPTIONAL, 'unexpected archive paths')
    return plan,paths


def inactive():
    for u in OLD:
        check(unit(u,'ActiveState')=='inactive' and unit(u,'MainPID')=='0'
              and unit(u,'ControlPID')=='0','old process still present: '+u)
    check(not run('ss','-Hln','sport = :8792 or sport = :8794'),'old listener remains')


def fingerprints(db,socket=None):
    # Compare ordered row digests within the host. Never log row contents.
    tables=sql(db,"""select schemaname||'.'||tablename from pg_tables
        where schemaname not in ('pg_catalog','information_schema')
        order by 1""",socket).splitlines()
    check(len(tables)==DBS[db][1], 'unexpected number of tables')
    result={}
    for name in tables:
        check(re.fullmatch(r'(identity|chat|ops|simc)\.[a-z_0-9]+',name),'unexpected relation')
        result[name]=sql(db, f"""set timezone to 'UTC';
            select count(*),coalesce(md5(string_agg(h,'' order by h collate "C")),'empty')
            from (select md5(row_to_json(t)::text) as h from {name} t) r""",socket)
    result['sequences']=sql(db,"""select schemaname,sequencename,last_value from pg_sequences
        where schemaname in ('identity','chat','ops','simc') order by 1,2""",socket)
    return result


def backup():
    archive=Path(tempfile.mkdtemp(dir=ROOT,prefix='archive-'))
    work=Path(tempfile.mkdtemp(dir='/var/tmp',prefix='chickenbro-offline-validation-'))
    postgres=pwd.getpwnam('postgres')
    os.chown(work,postgres.pw_uid,postgres.pw_gid)
    for db in DBS:
        catalog(db)
        drain(db)
        with (archive/(db+'.dump')).open('xb') as f:
            pg_process('pg_dump','-h','/var/run/postgresql','-p','5432','-Fc','--lock-wait-timeout=5s','-d',db,stdout=f)
            os.fsync(f.fileno())
        catalog(db)
    print('Two private custom-format archives prepared',flush=True)
    pg_process('initdb','-D',str(work/'data'),'--locale=en_US.UTF-8','--encoding=UTF8',
               '--auth-local=peer','--auth-host=reject')
    def ctl(*args):
        pg_process('pg_ctl','-D',str(work/'data'),'-w',*args)
    ctl('-l',str(work/'postgres.log'),'-o',f"-h '' -k {work} -p 54782 -c shared_buffers=32MB",'start')
    proof={}
    try:
        check(sql('postgres','show data_directory',work)==str(work/'data')
              and sql('postgres','show listen_addresses',work)=='','invalid recovery cluster')
        sql('postgres','CREATE ROLE wow_app NOLOGIN',work)
        for db in DBS:
            path=archive/(db+'.dump')
            sql('postgres',f'CREATE DATABASE {db}',work)
            with path.open('rb') as f:
                pg_process('pg_restore','--exit-on-error','-h',str(work),'-p','54782',
                           '--no-owner','--no-privileges','-d',db,stdin=f)
            source=fingerprints(db)
            check(source==fingerprints(db,work),'restore content mismatch: '+db)
            proof[db]={'file':str(path),'sha256':digest(path),'rows':source}
            print(db, len(source)-1,'tables and sequence state matched in separate recovery instance',flush=True)
    finally:
        ctl('-m','fast','stop')
    check(not (work/'data/postmaster.pid').exists(),'recovery cluster still running')
    work.rename(archive/'verified-instance')
    inactive()
    for db in DBS:
        catalog(db)
    save(ROLE,proof)
    print('Private database verification proof',digest(ROLE),flush=True)


def retire_and_check():
    plan,paths=checked()
    check(not ROLE.exists(),'database proof already exists')
    for f,stamp0 in plan['roots'].items():
        check(stamp(Path(f))[:5]==stamp0,'source changed: '+f)
    for db,pair in PAIRS.items():
        for u in pair:
            if unit(u,'ActiveState')=='active':
                check(check_source(db,u)==plan['pids'][u],'runtime changed: '+u)
            else:
                check(unit(u,'ActiveState')=='inactive','service transition')
        drain(db)
    for db,(api,worker) in PAIRS.items():
        if unit(api,'ActiveState')=='active':
            run('systemctl','stop',api)
        drain(db)
        if unit(worker,'ActiveState')=='active':
            run('systemctl','stop',worker)
        drain(db)
    inactive()
    print('Both retired service pairs drained and stopped, no old listeners',flush=True)
    check_references(paths)
    backup()
    check(summary()==plan['retained'],'retained service changed during validation')


if __name__=='__main__':
    os.umask(0o077)
    with locks():
        retire_and_check()
