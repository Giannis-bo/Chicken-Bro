"""Retire two legacy routes and limit the remaining Candidate to the SSH loopback endpoint."""
from contextlib import ExitStack, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time

ROOT = Path('/var/lib/chickenbro-retire-web-20261218')
NGX = Path('/etc/nginx/snippets')
SITE = Path('/etc/nginx/sites-enabled')
TEST = 'chickenbro-test-wow-v2-web.conf'
OLDAPI = 'chickenbro-test-api.chickenbro.cloud.conf'
QQ = 'chickenbro-qq-candidate.conf'
DUAL = 'chickenbro-poe2-candidate.conf'
BEFORE = {
    TEST: '4c3c5b7a471525751056db9fdb3ded30132c9038b05db3e7223b6675ed577331',
    OLDAPI: '0eb2a710df51f4da1bda4bb8a016f7cdbbf0c94dee099a3e7316a51f94d1eda9',
    QQ: 'dab0934ab3cc9170da9ab6a56d12056ba3774f8eaa60da8de671fc05da9181a3',
    DUAL: '00084da4d8b6dc6ad076db18cc278c9de42ff3fdc67559c4e9e59163f8ff47b5',
}
RETAIN = ('chickenbro-api','chickenbro-worker','chickenbro-poe2-candidate-api',
          'chickenbro-poe2-candidate-worker','chickenbro-qq-official','chickenbro-qq-official-worker')
OTHER = ('chickenworld','high-light','nginx')
CAND = '/poe2-candidate'
DENY = '    if ($realip_remote_addr != 127.0.0.1) { return 404; }\n'


def check(ok, why):
    if not ok:
        raise RuntimeError(why)


def run(*args):
    return subprocess.check_output(args, stderr=subprocess.PIPE, text=True).strip()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def summary():
    tracked = [*SITE.iterdir(), NGX/'chickenworld.conf', Path('/etc/chickenbro-test-login.env')]
    result = {'pins':{str(p):digest(p) for p in tracked},
              'pids':{n:int(run('systemctl','show',n,'-p','MainPID','--value')) for n in RETAIN+OTHER},
              'web':str(Path('/var/www/chickenbro-web/current').resolve(strict=True)),
              'backend':str(Path('/opt/chickenbro').resolve(strict=True))}
    check(all(pid>1 for pid in result['pids'].values()), 'retained unit unavailable')
    check(result['backend'].endswith('/review-20261218-baa9feeb576e7cf2'), 'newer backend')
    return result


@contextmanager
def locks():
    with ExitStack() as stack:
        for name in ('chickenbro-release','chickenbro-simc-runtime-update','chickenbro-candidate-validation'):
            h=stack.enter_context(Path('/run/lock',name+'.lock').open('a'))
            fcntl.flock(h, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def gone(path):
    end=' { access_log off; error_log /dev/null; add_header Cache-Control "no-store" always; return 410; }\n'
    return 'location = '+path+end+'location ^~ '+path+'/'+end


def render(old):
    qq=old[QQ].decode()
    mark='location ^~ /api/v2/auth/qq/callback {'
    check(qq.count(mark)==1, 'production callback missing')
    callback=qq[qq.index(mark):]
    check(':8790;' in callback and ':8794' not in callback, 'callback upstream drift')
    dual=old[DUAL].decode()
    dual=dual.replace('location = /poe2-candidate { return 302 /poe2-candidate/; }',
        'location = /poe2-candidate {\n'+DENY+'    return 302 /poe2-candidate/;\n}\n'
        'location = /poe2-candidate/api/v2 { return 404; }\n'
        'location = /poe2-candidate/api/v2/internal { return 404; }')
    for prefix in (CAND+'/', CAND+'/api/v2/'):
        location='location ^~ '+prefix+' {\n'
        check(dual.count(location)==1, 'candidate layout changed')
        dual=dual.replace(location,location+DENY)
    check(dual.count(DENY)==3 and 'internal/ { return 404;' in dual,'missing guard')
    return {TEST:gone('/test').encode(),OLDAPI:gone('/test').encode(),
            QQ:(gone('/web-candidate')+gone('/api/v2-candidate')+callback).encode(),
            DUAL:dual.encode()}


def replace(p,src,dst):
    check(not p.is_symlink() and p.read_bytes()==src, 'concurrent edit '+p.name)
    st=p.stat()
    with tempfile.NamedTemporaryFile(dir=p.parent,delete=False) as tmp:
        tmp.write(dst)
        tmp.flush()
        os.fchown(tmp.fileno(),st.st_uid,st.st_gid)
        os.fchmod(tmp.fileno(),stat.S_IMODE(st.st_mode))
        os.fsync(tmp.fileno())
    os.replace(tmp.name,p)


def http(path):
    return run('curl','--noproxy','*','--resolve','www.chickenbro.cloud:443:127.0.0.1',
               '-sS','--max-time','12','-o','/dev/null','-w','%{http_code}','https://www.chickenbro.cloud'+path)


def probe():
    for p in ('/test','/test/','/test/api/v2/health/readiness','/web-candidate/','/api/v2-candidate/health/readiness'):
        check(http(p)=='410', 'route still serving '+p)
    for p in ('/','/api/v2/health/readiness',CAND+'/',CAND+'/simc',CAND+'/poe2',CAND+'/api/v2/health/readiness'):
        check(http(p)=='200','local route failed '+p)
    for prefix in ('',CAND):
        check(http(prefix+'/api/v2/poe2/builds')=='401', 'owner guard unavailable')
    check(http(CAND+'/api/v2')=='404','slash redirect active')
    check(http(CAND+'/api/v2/internal/')=='404','internal endpoint exposed')


def apply(action):
    check(action in ('prepare','apply','seal','verify'), 'unexpected action')
    save=ROOT/'nginx-before'
    if action=='prepare':
        run('nginx','-t')
        info=summary()
        check(info['pins'][str(SITE/'wow-v2-web')]=='5f0ae7cd5a8a76182e3c65356d9c7791535ddb7865601b6df8c0d49b6af8000d','www drift')
        check(info['pins'][str(SITE/'api.chickenbro.cloud')]=='61d31d437bf3b58a1989bd26d9d792bb01f923813aba65c1333024ba3ff2fa76','api drift')
        check(all(digest(NGX/k)==v and not (NGX/k).is_symlink() for k,v in BEFORE.items()),'unexpected snippets')
        check(http('/')=='200' and http(CAND+'/api/v2/health/readiness')=='200','TLS preflight failed')
        save.mkdir(mode=0o700)
        (save/'identity.json').write_text(json.dumps(info,sort_keys=True))
        for k in BEFORE:
            (save/k).write_bytes((NGX/k).read_bytes())
    info=json.loads((save/'identity.json').read_text())
    check(summary()==info,'retained identities changed')
    check(all(digest(save/k)==v for k,v in BEFORE.items()),'backup mismatch')
    old={k:(save/k).read_bytes() for k in BEFORE}
    new=render(old)
    if action=='prepare':
        print('Verified HTTPS, 4 saved snippets, callback and retained service bindings')
        return
    if action in ('apply','seal'):
        targets = (DUAL,TEST,OLDAPI,QQ)
        if action=='seal':
            check(digest(NGX/DUAL)=='28e7ccd3edd61cd8e25ce8aba4d1de5ac3e2249352a05a63106eb81f3d97c1c1','guard changed')
            check(all((NGX/k).read_bytes()==new[k] for k in (TEST,QQ,OLDAPI)),'retired routes changed')
            old[DUAL]=(NGX/DUAL).read_bytes()
            targets=(DUAL,)
        done=[]
        try:
            for name in targets:
                replace(NGX/name,old[name],new[name])
                done.append(name)
            run('nginx','-t')
            run('systemctl','reload','nginx')
            for _ in range(30):
                if http('/test/')=='410' and http(CAND+'/api/v2')=='404':
                    break
                time.sleep(.25)
            probe()
            check(summary()==info, 'unrelated identity changed')
        except BaseException:
            for k in reversed(done):
                replace(NGX/k,new[k],old[k])
            run('nginx','-t')
            run('systemctl','reload','nginx')
            raise
    check(all((NGX/k).read_bytes()==new[k] for k in new),'snippet drift')
    run('nginx','-t')
    probe()
    print('TLS/loopback access, owner checks, 410 on retired locations, protected PIDs and sites verified')
    print(json.dumps({k:digest(NGX/k) for k in BEFORE},sort_keys=True))


if __name__=='__main__':
    os.umask(0o077)
    with locks():
        apply(sys.argv[1])
