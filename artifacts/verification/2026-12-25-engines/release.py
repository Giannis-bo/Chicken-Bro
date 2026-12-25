"""Root-only cloud cutover of a pinned pair. No migrations or changes to the official bot."""
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
import traceback

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import deploy as d
import activate_web as web
import activate_candidate as test
import recover_databases as recovery
import accept_release as checks
import accept_simc
import review_pob
import previous_release as old
import review_history
import report_history
from review_guard import transition
from release_common import atomic, digest, inventory, require
from runtime_files import runtime_files
from accept_web import safe_json

ROOT = Path('/var/lib/chickenbro-engines-20261225')
WORK = Path('/opt/chickenbro-candidates/engines-20261225')
PARENT = 'ab90b0a00c5eb16f16e364fd17bd0844ecbf11933229791f0dc3700984477593'
BASE = d.destinations('engines-20261224-'+PARENT[:16])
SIM = '3071974863886fe9e79f88f6c6b2dad9f69034e3'
SIM0 = old.SIM
V = 'v0.28.0@e149e23ace8f0af29a50b385d0703c28b3b74701'
POB = Path('/opt/chickenbro-poe2-runtime/e149e23a')
NEWENV = Path('/etc/chickenbro-poe2-20261225.env')
POE = {k:v.replace(str(old.POB),str(POB)) for k,v in old.POE.items()}
POE.update(POE2_ENGINE_VERSION=V, POE2_PREVIOUS_RUNTIME_ROOT=str(old.POB), POE2_026_RUNTIME_ROOT=web.POB)
BODY = ''.join(f'{k}="{v}"\n' for k,v in POE.items()).encode()
BINARY = web.SIMC.parent/'releases'/SIM
CAND = web.SIMC.parent/'candidate-20261225'


def exact(path, files):
    require(path.resolve(strict=True) == path and inventory(path) == files, 'file drift: '+str(path))


def stage(source, target, files):
    exact(source, files)
    if not target.exists():
        target.mkdir(mode=0o755)
        os.chmod(target, 0o755)
        for key in files:
            name = Path(key)
            require(not name.is_absolute() and '..' not in name.parts, 'invalid path')
            p = target/name
            p.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(source/name,p)
            p.chmod(0o644)
        for p in target.rglob('*'):
            if p.is_dir():
                p.chmod(0o755)
    exact(target, files)


def drop(target, backend, current):
    if target == 'candidate':
        return test.body({'backend':str(backend)})
    env = NEWENV if current else old.NEWENV
    return f'[Service]\nEnvironmentFile={web.REV_ENV}\nEnvironmentFile={env}\n'.encode()


def config(target):
    result = {}
    for unit in d.UNITS[target]:
        rows = d.environment(unit)
        if target == 'production':
            require(rows[-1][0] in (str(old.NEWENV), str(NEWENV)), 'POE2 override order')
            rows = rows[:-1]
        paths = [d.show(unit, 'FragmentPath'), *d.show(unit, 'DropInPaths').split()]
        require(paths[-1] == str(d.dropin(unit)), 'drop-in order')
        result[unit] = [rows, [[p,digest(Path(p))] for p in paths[:-1]]]
    return result


class Pair:
    def __init__(self, pin, target):
        require(target in d.PORT and re.fullmatch('[0-9a-f]{64}',pin), 'invalid target or digest')
        self.pin, self.target = pin, target
        self.root = ROOT / pin[:16]
        self.state = self.root/target
        self.db, self.units = d.DB[target],d.UNITS[target]
        self.new = d.destinations('engines-20261225-'+pin[:16])
        self.backend, self.previous = self.new['web'], BASE['web']
        self.current = d.pinned(self.root/'delivery.json',pin)
        self.old = d.pinned(self.root/'previous.json',PARENT)
        self.record = {'delivery':self.current}

    def materials(self):
        for group, manifest in ((BASE,self.old),(self.new,self.current)):
            for key in ('web',self.target):
                exact(group[key],manifest[key])
        exact(BINARY,self.current['simc'])
        exact(POB/'pob',self.current['pob'])
        require(runtime_files(POB/'root')==self.current['pobRoot'], 'LuaJIT files changed')
        exact(old.POB/'pob',self.old['pob'])
        require(BINARY == CAND.resolve() and (BINARY/'.commit').read_text().strip()==SIM
                and (BINARY/'binary.sha256').read_text().strip()==self.current['simc']['simc']
                and digest(web.SIMC.parent/'releases'/SIM0/'simc') == self.old['simc']['simc'], 'engine rollback material')
        require(NEWENV.read_bytes()==BODY and old.NEWENV.read_bytes()==old.BODY, 'env drift')
        require(digest(d.CLI/'bin/codex') == d.CLI_HASH, 'model changed')
        private = json.loads((self.root/'bindings.json').read_bytes())
        require(config(self.target)==private[self.target], 'service configuration drift')
        require(inventory(HERE)==private['tools'], 'tool drift')

    def links(self):
        links = {d.STATIC[self.target]:(BASE[self.target],self.new[self.target])}
        if self.target=='production':
            links.update({web.APP:(self.previous,self.backend),
                          web.SIMC:(BINARY.parent/SIM0,BINARY)})
        return links

    def verify(self, current, *, running=True):
        self.materials()
        backend = self.backend if current else self.previous
        for path,pair in self.links().items():
            require(path.is_symlink() and path.resolve(strict=True)==pair[current], 'link mismatch '+str(path))
        if self.target=='production':
            require(web.MARKER.read_text().strip()==(SIM if current else SIM0), 'commit drift')
        for unit in self.units:
            require(d.dropin(unit).read_bytes()==drop(self.target,backend,current), 'service binding '+unit)
        if not running:
            return
        for unit,role in zip(self.units,(b'server.app.main:app',b'server.app.worker.main')):
            web.wait_for_role(unit,role)
            cwd,env = d.process(unit)
            require(cwd==backend and Path(env['PYTHONPATH']).resolve()==backend and d.database(env)==self.db
                    and env['WOW_CODEX_RUNTIME_REVISION']==d.REVISION and env['WOW_CODEX_PROFILE']==d.PROFILES[self.target]
                    and env.get('WOW_WORKER_V2_SCOPE','web')=='web' and env['WOW_CHAT_DURABLE_ENABLED']=='1',
                    'role or database mismatch')
            require(all(env.get(k)==v for k,v in (POE if current else old.POE).items()), 'PoB settings mismatch')
            sim = Path(env.get('WOW_SIMC_BIN') or '/opt/wow-simc/current/simc')
            require(sim.resolve() == BINARY.parent/(SIM if current else SIM0)/'simc','SimC path mismatch')
        d.ready(d.PORT[self.target],partial=self.target=='candidate',timeout=65)
        checks.sample(self.target)
        require(not d.inactive_work(self.db), 'simulation recovery required')

    def switch(self, current):
        self.verify(not current)
        if self.target=='production' and current:
            candidate = Pair(self.pin,'candidate')
            candidate.verify(True)
            require((candidate.state/'passed.json').is_file(), 'Candidate not verified')
        if current:
            require((self.root/'recovery/verified.json').is_file(),'backup not checked')
        d.drain(self.db,d.idle)
        pairs = {self.db:self.units}
        stamp=time.time()
        def change(enable):
            for path, pair in self.links().items():
                if path.resolve()==pair[not enable]:
                    web.point(path, pair[not enable],pair[enable])
                require(path.resolve()==pair[enable], 'unexpected target')
            if self.target=='production':
                require(web.MARKER.read_text().strip() in (SIM,SIM0), 'marker changed')
                atomic(web.MARKER,((SIM if enable else SIM0)+'\n').encode(),0o644)
            for unit in self.units:
                path=d.dropin(unit)
                allowed=[drop(self.target,self.previous,False),drop(self.target,self.backend,True)]
                require(path.read_bytes() in allowed, 'unit changed')
                atomic(path,allowed[enable],0o644)
            d.service('daemon-reload')
            self.verify(enable,running=False)
            d.service('start',*self.units)
            self.verify(enable)
        def stop():
            return d.pause(pairs, d.idle)
        def safe():
            return d.stopped(pairs,d.idle)
        transition(stop, safe, lambda:change(current), lambda:change(not current))
        mark={'since':stamp,'active':current,'pids':[d.pid(u) for u in self.units],
              'delivery':self.pin,'seconds':round(time.time()-stamp,3)}
        safe_json(self.state/('activated.json' if current else 'restored.json'),mark)
        print(self.target, 'activated' if current else 'restored', mark, flush=True)


def stage_all(pin, commit):
    require(re.fullmatch('[a-f0-9]{40}',commit) and re.fullmatch('[a-f0-9]{64}',pin),'bad identity')
    src=WORK/('package-'+commit[:12])
    m=d.pinned(src/'delivery.json',pin)
    old=d.pinned(src/'previous.json',PARENT)
    require(m['parentDelivery']==PARENT and m['sourceCommit']==commit,'unbound release')
    dst=ROOT/pin[:16]
    dst.mkdir(mode=0o700,exist_ok=True)
    for filename in ('delivery.json','previous.json'):
        atomic(dst/filename,(src/filename).read_bytes())
    require((WORK/'work/runtime-simc/.commit').read_text().strip()==SIM, 'wrong build')
    exact(BINARY, m['simc'])
    if not CAND.is_symlink():
        CAND.symlink_to(BINARY)
    if not NEWENV.exists():
        atomic(NEWENV,BODY)
    new=d.destinations('engines-20261225-'+pin[:16])
    for key in ('web','candidate','production'):
        exact(BASE[key],old[key])
        stage(src/key,new[key],m[key])
    bindings={key:config(key) for key in d.PORT}
    bindings['tools']=inventory(HERE)
    safe_json(dst/'bindings.json',bindings)
    for key in d.PORT:
        pair=Pair(pin,key)
        pair.state.mkdir(mode=0o700,exist_ok=True)
        pair.verify(False)
        require(d.idle(pair.db),'active queue, retry before release')
        print(key,'prior deployment verified',flush=True)
    recovery.DB={key:d.DB[key] for key in d.PORT}
    if not (dst/'recovery/verified.json').exists():
        recovery.recovery(dst/'recovery',new['web'],'eng-'+pin[:16])
    print('staged',pin,flush=True)


def run(action, pin, scope):
    require(os.geteuid()==0 and __debug__ and HERE.parent==ROOT,'private root tools required')
    os.umask(0o077)
    with d.locks():
        if action=='stage':
            return stage_all(pin,scope)
        r=Pair(pin,scope)
        if action in ('apply','rollback'):
            return r.switch(action=='apply')
        r.verify(True)
        mark=json.loads((r.state/'activated.json').read_bytes())
        require(mark['pids']==[d.pid(u) for u in r.units] and mark['delivery']==pin,'intervening restart')
        if action=='verify':
            print(scope, 'verified', pin, flush=True)
            return
        if action=='observe':
            checks.observe(r)
        elif action in ('business','browser','chat','static'):
            w=checks.Checks(r)
            w.static()
            if action!='static':
                try:
                    w.issue()
                    if action=='business':
                        accept_simc.COMMIT=SIM
                        accept_simc.BUILD='12.1.7.71586'
                        accept_simc.SIMC_HASH=r.current['simc']['simc']
                        review_pob.ROOT=WORK
                        w.simc()
                        w.poe2()
                        w.roundtrip()
                        before = w.counts()
                        review_history.history(w, old.ROOT/PARENT[:16])
                        require(before == w.counts(), 'prior reads changed jobs or budgets')
                        report_history.history(w)
                    elif action=='browser':
                        w.browser()
                    else:
                        for game in ('wow','poe2'):
                            w.chat(game)
                finally:
                    if w.fixture is not None:
                        w.revoke()
        elif action=='seal':
            for key in ('business','browser','chat','observe'):
                require(json.loads((r.state/(key+'-ok.json')).read_bytes())==mark,'missing verification '+key)
            require(d.idle(r.db),'active work')
        else:
            raise ValueError('unknown action')
        r.verify(True)
        require(mark['pids']==[d.pid(u) for u in r.units], 'restart during acceptance')
        safe_json(r.state/('passed.json' if action=='seal' else action+'-ok.json'),mark)
        print(scope,action,'verified',flush=True)


if __name__=='__main__':
    try:
        run(*sys.argv[1:])
    except Exception as exc:
        frames=traceback.extract_tb(exc.__traceback__)
        print(type(exc).__name__,[(Path(f.filename).name,f.lineno) for f in frames[-7:]],flush=True)
        if type(exc) is RuntimeError and Path(frames[-1].filename).parent==HERE:
            print(str(exc)[:130])
        raise SystemExit(1) from None
