"""One-off, fail-closed retirement of the two superseded Web validation pairs.
No production DB writes, shared credential movement, data drops or public re-enable.
"""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

ROOT=Path('/var/lib/chickenbro-retire-web-20261218')
PINS=ROOT/'routes_final.py'
if hashlib.sha256(PINS.read_bytes()).hexdigest()!='b3d02d0eea7c404abb4c7e97a410d18957d8a5647d066ff70bccb7f1632a5b29':
    raise RuntimeError('unexpected access controller')
sys.path.insert(0,str(ROOT))
from routes_final import apply, check, locks, run, digest, summary

SYSTEM=Path('/etc/systemd/system')
PG=Path('/usr/lib/postgresql/16/bin')
DBS={'chickenbro_test':(18458090,15), 'chickenbro_qq_candidate_20260909':(18460533,17)}
PAIRS={list(DBS)[0]:('chickenbro-test-api','chickenbro-test-worker'),
       list(DBS)[1]:('chickenbro-qq-candidate-api','chickenbro-qq-candidate-worker')}
OLD=[u for units in PAIRS.values() for u in units]
APPS=[Path(s) for s in (
    '/opt/chickenbro-test',
    '/opt/chickenbro-releases/qq-a89dc8a334d892a826e80fcb2e1decdeadbdee47',
    '/opt/chickenbro-releases/qq-7a893c383d09f1a3a46e2d5cea66309bf7a74cff',
    '/var/www/chickenbro-qq-candidate','/var/lib/chickenbro-qq-candidate',
    '/etc/chickenbro-qq-candidate.env','/etc/chickenbro-test-simc-tools.env')]
OPTIONAL=[Path('/var/lib/chickenbro/test-worker-heartbeat.json'),Path('/var/lib/chickenbro/test-codex-jobs')]
UNITS=[SYSTEM/(u+'.service') for u in OLD]
ENABLE=[SYSTEM/'multi-user.target.wants'/p.name for p in UNITS[:2]]
SOURCES=APPS + UNITS + [Path(str(p)+'.d') for p in UNITS] + ENABLE
OFFLINE=ROOT/'offline'
GUARD=ROOT/'preflight.json'
ROLE=ROOT/'db-proof.json'


def pg_process(*args,stdin=None,stdout=subprocess.PIPE):
    p=subprocess.run(['runuser','-u','postgres','--',str(PG/args[0]),*args[1:]],cwd='/',
                     stdin=stdin,stdout=stdout,stderr=subprocess.PIPE,env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin',
                     'LANG':'C.UTF-8','PGOPTIONS':'-c statement_timeout=60000 -c lock_timeout=4000'})
    check(p.returncode==0,'database operation failed: '+args[0])
    return p.stdout


def sql(db,query,socket=None):
    check(db=='postgres' or db in DBS, 'database not allowed')
    target=['-h',socket,'-p','54782'] if socket else ['-h','/var/run/postgresql','-p','5432']
    return pg_process('psql','-XAtq','-v','ON_ERROR_STOP=1',*target,'-d',db,'-c',query).decode().strip()


def catalog(db,offline=False):
    oid,_=DBS[db]
    row=sql('postgres',f"""select datallowconn::int,datistemplate::int,
        (select count(*) from pg_stat_activity where datid=d.oid),
        (select count(*) from pg_prepared_xacts where database=d.datname),
        (select count(*) from pg_replication_slots where database=d.datname),
        (select count(*) from pg_subscription where subdbid=d.oid)
        from pg_database d where d.datname='{db}' and d.oid={oid}""")
    check(row==('0' if offline else '1')+'|0|0|0|0|0','unexpected database identity, activity or replication: '+db)


def drain(db):
    for _ in range(30):
        count=sql(db,"""select (select count(*) from
            (select status from ops.job_queue union all select status from chat.agent_runs
             union all select status from simc.simulation_jobs) q
             where status not in ('succeeded','failed','cancelled'))
            + (select count(*) from ops.job_queue where lease_expires_at>now())
            + (select count(*) from pg_publication)
            + (select count(*) from pg_largeobject_metadata)""")
        if count=='0':
            return
        time.sleep(2)
    raise RuntimeError('database still active: '+db)


def stamp(path):
    st=path.lstat()
    return [st.st_dev,st.st_ino,st.st_uid,st.st_gid,st.st_mode,
            os.readlink(path) if path.is_symlink() else digest(path) if path.is_file() else None]


def records(p):
    result={}
    for file in [p,*sorted(p.rglob('*'))] if p.is_dir() and not p.is_symlink() else [p]:
        row=stamp(file)
        check(row[0]==ROOT.stat().st_dev and (stat.S_ISDIR(row[4]) or stat.S_ISREG(row[4])
              or stat.S_ISLNK(row[4])),'unexpected file type or mounted data: '+str(p))
        result[str(file.relative_to(p))]=row
    return result


def unit(name,field):
    return run('systemctl','show',name,'-p',field,'--value')


def check_source(db,u):
    pid=int(unit(u,'MainPID'))
    check(pid>1 and unit(u,'ActiveState')=='active','wrong runtime: '+u)
    proc=Path('/proc',str(pid))
    env=dict(line.split('=',1) for line in (proc/'environ').read_text().split('\0') if '=' in line)
    expected=APPS[0]/'current' if u in OLD[:2] else APPS[1+OLD[2:].index(u)]
    check(urlsplit(env['WOW_DATABASE_URL']).path=='/'+db and (proc/'cwd').resolve()==expected.resolve(),
          'unexpected runtime source: '+u)
    check(unit(u,'UnitFileState')==('enabled' if u in OLD[:2] else 'disabled')
          and unit(u,'FragmentPath')==str(SYSTEM/(u+'.service')), 'unit path changed: '+u)
    for key in ('RequiredBy','TriggeredBy','PartOf','ConsistsOf','BoundBy','PropagatesStopTo'):
        check(not unit(u,key),'unexpected dependency '+u+'/'+key)
    return pid


def check_references(paths):
    # Inspect file references without emitting process arguments or configuration contents.
    targets=tuple(str(p)+'/' for p in paths)
    for d in Path('/proc').iterdir():
        if not d.name.isdigit():
            continue
        for f in [d/'cwd',d/'exe',*list((d/'fd').glob('*'))]:
            try:
                link=os.readlink(f)
            except OSError:
                continue
            check(not (link+'/').startswith(targets),'active file reference, pid '+d.name)
    for p in [*SYSTEM.rglob('*'),*Path('/etc/cron.d').glob('*')]:
        if not p.is_file() or p.is_symlink() or (str(p)+'/').startswith(targets):
            continue
        data=p.read_bytes()
        check(not any(str(item).encode() in data for item in APPS+OPTIONAL),'external service reference: '+str(p))


def contents(path):
    return json.loads(path.read_text())


def save(path,data):
    with path.open('x') as f:
        json.dump(data,f,sort_keys=True)
        f.flush()
        os.fsync(f.fileno())


def prepare():
    check(not GUARD.exists(), 'preflight exists')
    before={}
    for db,pair in PAIRS.items():
        for u in pair:
            before[u]=check_source(db,u)
        drain(db)
    for p in ENABLE:
        check(p.is_symlink() and p.resolve()==SYSTEM/p.name, 'unexpected enablement')
    paths=SOURCES+[p for p in OPTIONAL if p.exists()]
    check(all(p.is_symlink()==(p in ENABLE) for p in paths),'unexpected top-level symlink')
    pinned={str(p):records(p) for p in paths if p not in OPTIONAL+[APPS[4]]}
    for p in paths:
        check(p.lstat().st_dev==ROOT.stat().st_dev,'cross-device move')
    pre={'paths':list(map(str,paths)),'pinned':pinned,'roots':{str(p):stamp(p)[:5] for p in paths if p not in OPTIONAL},'pids':before,'retained':summary(),'databases':DBS}
    save(GUARD,pre)
    print('Preflight',len(paths),'paths,',len(before),'dedicated services, two idle queues')
    print('preflight.sha256',digest(GUARD))

if __name__=='__main__':
    os.umask(0o077)
    with locks():
        apply('verify')
        prepare()
