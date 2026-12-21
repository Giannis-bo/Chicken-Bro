"""Pinned one-pair cutover. This file runs only from the root-owned release tools directory."""
import json
import os
from pathlib import Path
import re
import sys
import time

from activate_web import APP, WEB, point, wait_for_role
from activate_candidate import WEB as CANDIDATE_WEB
from stage_official import (NEXT as OLD_QQ, UNITS as QQ_UNITS, CHANNEL, check_channel,
                            ready_official)
from stage_review import environment
from release_common import (PRIVATE, CLI, CLI_HASH, CODEX_HOME, REVISION, SIMC_HASH, HTTP,
                            atomic, database, digest, dropin, empty, inventory, pid, process,
                            query, ready, require, service, show)
from review_guard import locks, pause, stopped, transition
from recover_databases import DB, migrate, recovery

TOOLS = Path(__file__).resolve().parent
OFFICIAL_PIN = '9283743591adb0c36a190c10b3986bf2dce38893bca7e39fea9f081441eb1d07'
WEB_PIN = '26d73c62702a208dcd9a9cbcb21355b0c6cbe352dcd41412749ab15a43f201cf'
UNITS = {'production': ('chickenbro-api', 'chickenbro-worker'),
         'candidate': ('chickenbro-poe2-candidate-api', 'chickenbro-poe2-candidate-worker'),
         'qqbot': QQ_UNITS}
ROOT = Path('/var/lib/chickenbro-architecture-20261221')
STATIC = {'production': WEB, 'candidate': CANDIDATE_WEB}
PORT = {'production': 8790, 'candidate': 8796}
OLD_WEB = Path('/opt/chickenbro-releases/review-20261218-baa9feeb576e7cf2')
OLD_STATIC = {k: Path('/var/www/chickenbro-web/releases') / (OLD_WEB.name + '-' + k) for k in PORT}
PROFILES = {'production': 'chickenbro-production', 'candidate': 'chickenbro-candidate',
            'qqbot': 'chickenbro-official'}


def pinned(path, pin):
    require(re.fullmatch('[a-f0-9]{64}', pin) and digest(path) == pin, 'release identity changed')
    return json.loads(path.read_bytes())


def old(target):
    return OLD_QQ if target == 'qqbot' else OLD_WEB


def destinations(label):
    return {'web': Path('/opt/chickenbro-releases') / label,
            'compat': Path('/opt/chickenbro-releases') / (label + '-compat'),
            'qqbot': Path('/opt/chickenbro-qq-official-releases') / label,
            **{key: Path('/var/www/chickenbro-web/releases') / (label + '-' + key) for key in PORT}}


def config(target):
    # This record contains private fingerprints only and stays beneath ROOT.
    files = [CODEX_HOME / (PROFILES[target] + '.config.toml')]
    if target == 'qqbot':
        files.append(CHANNEL)
    else:
        files.extend([Path('/opt/wow-simc') / ('current' if target == 'production' else 'candidate-20261218') / 'simc',
                      Path('/opt/chickenbro-poe2-runtime/3d6df1a6/root/usr/bin/luajit-new'),
                      Path('/opt/chickenbro-poe2-runtime/7d6f530c/root/usr/bin/luajit')])
    launcher = Path('/usr/local/bin/codex') if target == 'production' else CLI / 'bin/codex'
    require(launcher.resolve() == CLI / 'bin/codex', 'launcher target drift')
    result = {'launcher': str(launcher.resolve())}
    for unit in UNITS[target]:
        result['environment:' + unit] = environment(unit)
        paths = [show(unit, 'FragmentPath'), *show(unit, 'DropInPaths').split()]
        require(str(dropin(unit)) in paths, 'missing existing service override')
        files.extend(Path(path) for path in paths if target == 'production' or path != str(dropin(unit)))
    result.update({str(p): digest(p) for p in files})
    return result


def check_old(target):
    if target == 'qqbot':
        data = pinned(PRIVATE / 'official/manifest.json', OFFICIAL_PIN)
        require(inventory(OLD_QQ) == data['after'], 'previous official package drift')
    else:
        data = pinned(PRIVATE / 'v6/manifest.json', WEB_PIN)
        require(inventory(OLD_WEB, True) == data['runtime'], 'previous backend drift')
        require(inventory(OLD_STATIC[target]) == data[target + 'Files'], 'previous H5 drift')


def idle(db):
    if db == DB['qqbot']:
        return query(db, """SELECT (SELECT count(*) FROM qq_channel.inbox WHERE state IN ('pending','running'))+
            (SELECT count(*) FROM qq_channel.outbox WHERE state IN ('pending','sending'))+
            (SELECT count(*) FROM qq_channel.official_queries WHERE completed_at IS NULL)""") == '0' and empty(db)
    require(db in (DB['candidate'], DB['production']), 'unexpected database')
    if not empty(db):
        return False
    if query(db, "SELECT to_regclass('poe2.build_import_requests') IS NULL") == 't':
        return True
    return query(db, """SELECT count(*) FROM poe2.build_import_requests WHERE
                 status IN ('queued','running') OR (status='reserved' AND lease_expires_at>now())""") == '0'


def check_pair(target, backend, static=None, *, since=None, fresh=False):
    profile = PROFILES[target]
    roles = (b'server.app.channels.qq_official.runtime' if target == 'qqbot' else b'server.app.main:app',
             b'server.app.worker.main')
    require(digest(CLI / 'bin/codex') == CLI_HASH, 'model runtime drift')
    for unit, role in zip(UNITS[target], roles):
        wait_for_role(unit, role)
        cwd, env = process(unit)
        require(cwd == backend and database(env) == DB[target] and env['WOW_CODEX_RUNTIME_REVISION'] == REVISION
                and env['WOW_CODEX_PROFILE'] == profile and Path(env['WOW_CODEX_BIN']).resolve() == CLI / 'bin/codex'
                and env['WOW_CODEX_BIN'] == ('/usr/local/bin/codex' if target == 'production' else str(CLI / 'bin/codex')),
                'wrong effective process: ' + unit)
        if target == 'qqbot':
            require(env['WOW_WORKER_V2_SCOPE'] == 'qq_official', 'official isolation lost')
        else:
            require(env.get('WOW_WORKER_V2_SCOPE', 'web') == 'web' and env.get('WOW_CHAT_DURABLE_ENABLED') == '1'
                    and env['POE2_ENGINE_VERSION'].startswith('v0.26.0@3d6df1a6')
                    and env['POE2_LEGACY_RUNTIME_ROOT'] == '/opt/chickenbro-poe2-runtime/7d6f530c'
                    and Path(env['PYTHONPATH']).resolve() == backend, 'wrong web mode or engine')
            binary = Path(env.get('WOW_SIMC_BIN') or '/opt/wow-simc/current/simc')
            require(digest(binary) == SIMC_HASH, 'SimC binary drift')
    if target == 'qqbot':
        ready_official(since if since is not None else time.time() - 24)
        if fresh:
            path = Path('/var/lib/chickenbro/qq-official/worker-heartbeat.json')
            require(path.stat().st_mtime >= since and time.time() - path.stat().st_mtime <= 24, 'stale official worker')
    else:
        require(STATIC[target].resolve() == static, 'H5 pointer mismatch')
        if target == 'production':
            require(APP.resolve() == backend, 'production backend pointer mismatch')
        ready(PORT[target], partial=target == 'candidate')
        if fresh:
            with HTTP.open(f'http://127.0.0.1:{PORT[target]}/api/v2/health/readiness', timeout=8) as response:
                body = json.load(response)
            require(body.get('stale') is False and body.get('sampledAt') and all(
                body['components']['worker_' + lane]['status'] == 'ready'
                for lane in ('chat','simc','poe2','poe2_import')), 'worker lane unavailable')


def probe(delivery=None):
    initial = {}
    for target in UNITS:
        check_old(target)
        previous, _ = process(UNITS[target][0])
        if previous != old(target):
            require(target in PORT and delivery and previous.parent == OLD_WEB.parent
                    and re.fullmatch(r'arch-20261221-[a-f0-9]{16}(?:-[a-z0-9]{1,3})?-compat', previous.name)
                    and inventory(previous) == delivery['compat'], 'unexpected serving release')
        initial[target] = str(previous)
        check_pair(target, previous, OLD_STATIC.get(target))
        require(config(target), 'no config binding')
        print(target, 'verified serving source, process, environment and release', 'idle', idle(DB[target]))
    require(show('chickenbro-simc-runtime-update', 'ActiveState') == 'inactive', 'engine updater active')
    return initial


def prepare(source, delivery_pin, attempt=''):
    require(re.fullmatch(r'[a-z0-9]{0,3}', attempt), 'invalid staging attempt')
    delivery = pinned(source / 'delivery.json', delivery_pin)
    commit = delivery['sourceCommit']
    require(re.fullmatch('[0-9a-f]{40}', commit), 'invalid source commit')
    label = 'arch-20261221-' + delivery_pin[:16] + ('-' + attempt if attempt else '')
    folders = destinations(label)
    state = ROOT / label
    initial = probe(delivery)
    ROOT.mkdir(mode=0o700, exist_ok=True)
    require(ROOT.resolve() == ROOT and ROOT.stat().st_uid == 0 and ROOT.stat().st_mode & 0o077 == 0,
            'invalid private storage')
    state.mkdir(mode=0o700)
    require(source == source.resolve() and source.is_relative_to(Path('/var/tmp')), 'unexpected source')
    for key, dst in folders.items():
        require(dst.parent == dst.parent.resolve() and not dst.exists(), 'unexpected destination')
        expected = delivery[key]
        require(inventory(source / key) == expected, 'unbound delivery')
        dst.mkdir(mode=0o755)
        os.chmod(dst, 0o755)
        for name, sha in expected.items():
            src, dest = source / key / name, dst / name
            require(re.fullmatch(r'[a-zA-Z0-9._/-]+',name) and dest.resolve() == dest and dest.is_relative_to(dst)
                    and src.resolve() == src and digest(src) == sha, 'invalid source file')
            dest.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            atomic(dest, src.read_bytes(), 0o644)
        for path in dst.rglob('*'):
            if path.is_dir():
                path.chmod(0o755)
        require(inventory(dst) == expected, 'copy mismatch')
    print('staged five verified directories', label, flush=True)
    before = {target: config(target) for target in UNITS}
    overrides = {}
    for target in ('candidate', 'qqbot'):
        for unit in UNITS[target]:
            raw = dropin(unit).read_text()
            count = 2 if target == 'candidate' else 1
            require(raw.count(initial[target]) == count and 'WorkingDirectory=' + initial[target] in raw,
                    'unexpected override')
            overrides[unit] = [raw, raw.replace(initial[target], str(folders['web' if target == 'candidate' else 'qqbot']))]
            atomic(state / (unit + '.before'), raw.encode())
    backups = recovery(state / 'recovery', folders['web'], label)
    record = {'label':label, 'delivery':delivery, 'deliveryPin':delivery_pin, 'bindings':before, 'overrides':overrides,
              'tools':inventory(TOOLS), 'backups':backups, 'initial':initial}
    require(before == {t: config(t) for t in UNITS}, 'configuration changed while preparing')
    path = state / 'pinned.json'
    atomic(path, json.dumps(record, sort_keys=True).encode())
    print('prepared', label, digest(path), flush=True)


class Release:
    def __init__(self, label, pin, target, mode='release'):
        require(mode == 'release' or (mode == 'drill' and target == 'candidate'), 'drill is Candidate-only')
        require(re.fullmatch(r'arch-20261221-[0-9a-f]{16}(?:-[a-z0-9]{1,3})?', label) and target in DB, 'wrong release or target')
        self.root = ROOT / label
        self.record = pinned(self.root / 'pinned.json', pin)
        self.pin = pin
        require(self.record['label'] == label and self.record['tools'] == inventory(TOOLS), 'launcher changed')
        self.target = target
        self.db = DB[target]
        self.units = UNITS[target]
        self.paths = destinations(label)
        self.key = 'qqbot' if target == 'qqbot' else 'web'
        self.backend = self.paths[self.key]
        self.static = self.paths.get(target) if target in PORT else None
        self.state = self.root / (target if mode == 'release' else target + '-drill')
        if mode == 'drill':
            require(not (self.root / target / 'started.json').exists(), 'cannot drill after release')
        self.state.mkdir(mode=0o700, exist_ok=True)
        self.pairs = {self.db: self.units}
        self.initial = Path(self.record['initial'][target])
        self.previous = self.initial
        records = [self.state / 'recovered.json']
        if target == 'candidate' and mode == 'release':
            records.insert(0, self.root / 'candidate-drill' / 'recovered.json')
        for path in records:
            if path.exists():
                prior = json.loads(path.read_bytes())
                require(prior['pin'] == pin and Path(prior['backend']) in self.allowed_previous(),
                        'previous recovery not bound')
                self.previous = Path(prior['backend'])

    def allowed_previous(self):
        return {self.initial, self.paths['compat']} if self.target in PORT else {self.initial}

    def override_for(self, unit, backend):
        prior, after = self.record['overrides'][unit]
        if backend == self.backend:
            return after.encode()
        require(backend in self.allowed_previous(), 'unknown override destination')
        return prior.replace(str(self.initial), str(backend)).encode()

    def check_bindings(self):
        require(self.record['bindings'][self.target] == config(self.target), 'runtime binding drift')
        require(show('chickenbro-simc-runtime-update','ActiveState') == 'inactive', 'updater active')

    def overrides(self, new):
        if self.target == 'production':
            return {}
        backend = self.backend if new else self.previous
        return {dropin(unit): self.override_for(unit, backend) for unit in self.units}

    def links(self, new):
        result = {}
        if self.target == 'production':
            result[APP] = self.backend if new else self.previous
        if self.target in PORT:
            result[STATIC[self.target]] = self.static if new else OLD_STATIC[self.target]
        return result

    def check_paths(self, new):
        self.check_bindings()
        for path, body in self.overrides(new).items():
            require(not path.is_symlink() and path.read_bytes() == body, 'override mismatch')
        for path, expected in self.links(new).items():
            require(path.is_symlink() and Path(os.readlink(path)) == expected, 'release link changed')

    def material(self, rollback):
        self.check_bindings()
        require(digest(CLI / 'bin/codex') == CLI_HASH, 'model runtime drift')
        check_old(self.target)
        if self.target in PORT:
            for folder in self.allowed_previous() - {OLD_WEB}:
                require(folder.resolve() == folder and inventory(folder) == self.record['delivery']['compat'],
                        'rollback package changed')
        if not rollback:
            for k in {self.key, self.target}:
                require(self.paths[k].resolve() == self.paths[k] and
                        inventory(self.paths[k]) == self.record['delivery'][k], 'new release files changed')
            backup = self.record['backups'][self.target]
            require(backup['verified'] and digest(self.root/'recovery'/(self.target+'.dump')) == backup['sha256'],
                    'unverified recovery')
        if self.target == 'qqbot':
            check_channel()

    def verify(self, new):
        self.check_paths(new)
        self.material(not new)
        if new:
            mark = json.loads((self.state/'activated.json').read_bytes())
            require(mark['pin'] == self.pin and mark['pids'] == [pid(u) for u in self.units],
                    'active identity changed since cutover')
        check_pair(self.target, self.backend if new else self.previous,
                   self.static if new else OLD_STATIC.get(self.target),
                   since=mark['since'] if new else None, fresh=new)

    def start(self, new):
        def validate():
            self.check_bindings()
            for path, body in self.overrides(new).items():
                require(not path.is_symlink() and path.read_bytes() == body, 'unexpected unit before start')
            if self.target == 'production':
                require(APP.resolve() == (self.backend if new else self.previous), 'unexpected backend before start')
            if self.target == 'qqbot':
                check_channel()
        validate()
        if self.target != 'production':
            service('daemon-reload')
            validate()
        started = time.time()
        service('start', *self.units)
        if self.target in PORT:
            ready(PORT[self.target], partial=self.target == 'candidate')
        else:
            ready_official(started)
        return started

    def check_recoverable(self):
        self.check_bindings()
        mark = self.state / 'started.json'
        require(mark.is_file() and not mark.is_symlink(), 'missing release attempt')
        bind = json.loads(mark.read_bytes())
        require(bind.get('pin') == self.pin and bind.get('target') == self.target,
                'different release or target')
        require(not (self.state / 'recovered.json').exists(), 'rollback already completed')
        # Validate *every* destination before stopping services or rewriting the
        # first file. A crash may leave any subset pointing at this release.
        if self.target != 'production':
            for unit in self.units:
                path = dropin(unit)
                valid = [self.override_for(unit, p) for p in self.allowed_previous() | {self.backend}]
                require(not path.is_symlink() and path.read_bytes() in valid, 'unrelated override')
        for path, expected in self.links(True).items():
            allowed = self.allowed_previous() if path == APP else {OLD_STATIC[self.target]}
            require(path.is_symlink() and Path(os.readlink(path)) in allowed | {expected}, 'unrelated pointer')

    def restore(self):
        self.material(True)
        self.check_recoverable()
        require(stopped(self.pairs, idle), 'recovery requires stopped, drained consumers')
        if self.target in PORT:
            migrated = query(self.db, """SELECT EXISTS (SELECT 1 FROM ops.schema_migrations
                       WHERE id='0022_poe2_worker_reliability')""")
            require(migrated in ('t','f'), 'unknown schema state')
            if migrated == 't':
                self.previous = self.paths['compat']
        for unit in self.units if self.target != 'production' else ():
            path = dropin(unit)
            previous = self.override_for(unit, self.previous)
            current = path.read_bytes()
            valid = [self.override_for(unit, p) for p in self.allowed_previous() | {self.backend}]
            require(not path.is_symlink() and current in valid, 'override replaced')
            if current != previous:
                atomic(path, previous, 0o644)
        for path, previous in self.links(False).items():
            current = Path(os.readlink(path))
            if current != previous:
                require(current == self.links(True)[path] or
                        (path == APP and current in self.allowed_previous()), 'unexpected live pointer')
                point(path, current, previous)
        self.check_paths(False)
        self.start(False)
        self.verify(False)
        atomic(self.state/'recovered.json', json.dumps({'pin':self.pin, 'at':time.time(),
                                                      'backend':str(self.previous)}).encode())
        print(self.target, 'application recovery verified, additive migrations retained', flush=True)

    def forward(self):
        self.check_paths(False)
        require(stopped(self.pairs, idle), 'unexpected work before mutation')
        self.material(False)
        if self.target != 'qqbot':
            applied = migrate(self.target, self.backend)
            print(self.target, 'new migrations', applied, flush=True)
        self.check_paths(False)
        for path, body in self.overrides(True).items():
            require(path.read_bytes() == self.overrides(False)[path], 'unexpected unit change')
            atomic(path, body, 0o644)
        if self.target == 'production':
            point(APP, self.previous, self.backend)
        started = self.start(True)
        if self.target in PORT:
            point(STATIC[self.target], OLD_STATIC[self.target], self.static)
        mark = {'pin': self.pin, 'since': started, 'pids': [pid(u) for u in self.units]}
        atomic(self.state/'activated.json', json.dumps(mark).encode())
        self.verify(True)
        print(self.target, 'verified target services and assets', flush=True)

    def run(self, action):
        if action in ('verify', 'previous'):
            self.verify(action == 'verify')
            print(self.target, action, 'verified')
            return
        require(action in ('preflight', 'apply', 'rollback', 'check-recovery'), 'invalid action')
        rolling = action in ('rollback','check-recovery')
        self.material(rolling)
        if rolling:
            self.check_recoverable()
            if action == 'check-recovery':
                self.verify(True)
                print(self.target, 'recovery paths, tools, database and configuration bound')
                return
        else:
            self.verify(False)
            require(not (self.state/'started.json').exists(), 'attempt already recorded')
            gate = self.state / 'preflight.json'
            if action == 'preflight':
                require(idle(self.db), 'active work during preflight')
                atomic(gate, json.dumps({'pin':self.pin,'time':time.time(),
                       'pids':[pid(u) for u in self.units]}).encode())
                print(self.target, 'preflight passed')
                return
            prior = json.loads(gate.read_bytes())
            require(prior['pin'] == self.pin and 0 <= time.time()-prior['time'] <= 900
                    and [pid(u) for u in self.units] == prior['pids'], 'preflight stale')
        other = {u: pid(u) for target in UNITS if target != self.target for u in UNITS[target]}

        def stop():
            self.check_recoverable()
            return pause(self.pairs, idle, before_start=self.check_bindings)

        def safe():
            self.check_bindings()
            return stopped(self.pairs, idle)

        if rolling:
            from review_guard import fence
            fence(stop, safe)
            self.restore()
        else:
            # Persist the attempt before ingress can stop. Even an interrupted
            # first pause now has a pinned recovery path.
            atomic(self.state/'started.json', json.dumps({'pin':self.pin, 'target':self.target,
                                                        'at':time.time()}).encode())
            transition(stop, safe, self.forward, self.restore)
        require(other == {u: pid(u) for u in other}, 'unrelated service changed')


def main(action, *args):
    require(os.geteuid() == 0 and __debug__, 'root with Python assertions required')
    os.umask(0o077)
    with locks():
        if action == 'probe':
            probe()
        elif action == 'prepare':
            source, pin, *attempt = args
            prepare(Path(source), pin, *attempt)
        else:
            Release(*args).run(action)


if __name__ == '__main__':
    main(*sys.argv[1:])
