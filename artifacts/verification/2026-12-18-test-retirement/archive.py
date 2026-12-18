"""Detach exactly the verified Web-only test resources, keeping full offline recovery material."""
from pathlib import Path
import hashlib
import os
import sys

BASE=Path('/var/lib/chickenbro-retire-web-20261218')
if hashlib.sha256((BASE/'stop_and_verify.py').read_bytes()).hexdigest()!='2ca0ae7abe30947a413463442a32c4ce8820b06bb23c014fbd6ac25cddcb8e2c':
    raise RuntimeError('operator changed')
sys.path.insert(0,str(BASE))
from stop_and_verify import *

DBPROOF='f83f15882501b3a3de5fef21f8a10a252a58a3a5098846be13568fc72523fd71'
FROZEN=ROOT/'frozen.json'
FINISHED=ROOT/'retired.json'


def store_path(p):
    return OFFLINE / p.relative_to('/')


def validate_archives():
    check(digest(ROLE)==DBPROOF,'backup proof mismatch')
    proofs=contents(ROLE)
    check(proofs.keys()==DBS.keys(),'backup coverage changed')
    for db,r in proofs.items():
        path=Path(r['file'])
        check(path.parent.parent==ROOT and digest(path)==r['sha256'],'database archive changed')
        check((path.parent/'verified-instance/data/PG_VERSION').read_text().strip()=='16'
              and not (path.parent/'verified-instance/data/postmaster.pid').exists(),'recovery cluster unavailable or online')
    return proofs


def freeze(plan,paths):
    check(not FROZEN.exists() and not OFFLINE.exists(),'retirement already prepared')
    inactive()
    check_references(paths)
    proofs=validate_archives()
    inventory={}
    for p in paths:
        current=records(p)
        if str(p) in plan['pinned']:
            check(current==plan['pinned'][str(p)],'preflight path changed: '+str(p))
        if str(p) in plan['roots']:
            check(stamp(p)[:5]==plan['roots'][str(p)],'changed owner: '+str(p))
        inventory[str(p)]=current
    for db in DBS:
        catalog(db)
        drain(db)
        check(fingerprints(db)==proofs[db]['rows'],'source changed after verification')
        catalog(db)
    check(summary()==plan['retained'],'retained service changed')
    save(FROZEN,inventory)
    print('Final inventory prepared',digest(FROZEN),flush=True)


def detach(paths,inventory):
    validate_archives()
    inactive()
    check_references(paths)
    # No database drop or data rewrite. A sealed name cannot be reprovisioned as an empty test DB.
    for db,(oid,_) in DBS.items():
        state=sql('postgres',f"select datallowconn::int from pg_database where datname='{db}' and oid={oid}")
        if state=='1':
            catalog(db)
            drain(db)
            check(fingerprints(db)==contents(ROLE)[db]['rows'],'db changed before seal')
            catalog(db)
            sql('postgres','ALTER DATABASE "'+db+'" ALLOW_CONNECTIONS false')
        catalog(db,True)
    print('Both retired databases sealed, no connections',flush=True)
    OFFLINE.mkdir(mode=0o700,exist_ok=True)
    for p in [*ENABLE,*UNITS,*[q for q in paths if q not in ENABLE+UNITS]]:
        dest=store_path(p)
        if not os.path.lexists(dest):
            check(stamp(p)==inventory[str(p)]['.'],'source inode changed: '+str(p))
            dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            p.rename(dest)
        if p in UNITS and not os.path.lexists(p):
            p.symlink_to('/dev/null')
    run('systemctl','daemon-reload')
    print('Detached dedicated resources and masked four units',flush=True)


def verify(plan,paths,inventory):
    validate_archives()
    inactive()
    for db in DBS:
        catalog(db,True)
    for unit_name in OLD:
        check(unit(unit_name,'LoadState')=='masked' and unit(unit_name,'UnitFileState')=='masked',
              'service not masked: '+unit_name)
    for p in paths:
        if p in UNITS:
            check(p.is_symlink() and os.readlink(p)=='/dev/null','mask drift')
        else:
            check(not os.path.lexists(p),'unexpected active path: '+str(p))
        check(records(store_path(p))==inventory[str(p)],'archive content changed: '+str(p))
    check_references(paths)
    check(summary()==plan['retained'],'retained service changed')
    apply('verify')
    result={'paths':len(paths),'entries':sum(len(v) for v in inventory.values()),'units':OLD,
            'dbTables':[v[1] for v in DBS.values()],'connections':0,'offline':True,
            'guard':PIN,'backupProof':DBPROOF,'frozen':digest(FROZEN)}
    print(json.dumps(result,sort_keys=True))
    if not FINISHED.exists():
        save(FINISHED,result)
    check(contents(FINISHED)==result,'retirement record changed')


if __name__=='__main__':
    os.umask(0o077)
    with locks():
        plan,paths=checked()
        check(sys.argv[1] in ('freeze','detach','verify'),'unsupported action')
        if sys.argv[1]=='freeze':
            freeze(plan,paths)
        else:
            check(len(sys.argv)==3 and digest(FROZEN)==sys.argv[2],'expected exact inventory')
            inventory=contents(FROZEN)
            check(set(inventory)==set(map(str,paths)),'archive coverage changed')
            if sys.argv[1]=='detach':
                detach(paths,inventory)
            verify(plan,paths,inventory)
