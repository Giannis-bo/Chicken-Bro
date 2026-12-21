"""Pinned one-pair cutover. This file runs only from the root-owned release tools directory."""
import json
import os
from pathlib import Path
import re
import sys
import time

from activate_web import APP, WEB, point, wait_for_role
from activate_candidate import WEB as CANDIDATE_WEB
from stage_official import (NEXT as OLD_QQ, UNITS as QQ_UNITS, CHANNEL, CHANNEL_SHA,
                            HEALTH as QQ_HEALTH, check_channel,
                            ready_official)
from stage_review import environment
from release_common import (PRIVATE, CLI, CLI_HASH, CODEX_HOME, REVISION, SIMC_HASH, HTTP,
                            atomic, database, digest, drain, dropin, empty, inventory, pid, process,
                            query, ready, require, service, show)
from review_guard import fence, locks, pause, stopped
from recover_databases import DB, migrate, reconcile, recovery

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
        files.extend([CHANNEL, CHANNEL.with_name('credentials.json')])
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


def inactive_work(db):
    if db == DB['qqbot']:
        return int(query(db, """SELECT count(*) FROM qq_channel.inbox i
            JOIN qq_channel.official_queries q ON q.inbox_id=i.id
            WHERE i.state IN ('done','failed') AND q.completed_at IS NULL"""))
    require(db in (DB['candidate'], DB['production']), 'unexpected database')
    return int(query(db, """SELECT count(*) FROM ops.job_queue q
        JOIN simc.simulation_jobs j ON j.id=q.id WHERE q.domain='simc'
        AND q.command_type='run_simulation' AND q.status='failed'
        AND j.status IN ('queued','running')"""))


def official_backlog(path, since=None):
    stamp = path.stat().st_mtime
    require(not path.is_symlink() and path.stat().st_mode & 0o077 == 0
            and 0 <= time.time()-stamp <= 24 and (since is None or stamp >= since), 'stale official worker')
    data = json.loads(path.read_bytes())
    lanes = data.get('lanes')
    require(data.get('schemaVersion') == 'chickenbro-worker-heartbeat-v2' and isinstance(lanes,dict)
            and set(lanes) == {'qq_inbox','qq_outbox','qq_queries'}, 'missing official queue monitor')
    for stats in lanes.values():
        require(isinstance(stats,dict) and set(stats) == {'pending','oldestSeconds','overdue'}
                and all(type(n) is int and n >= 0 for n in stats.values())
                and stats['overdue'] == 0 and stats['oldestSeconds'] < 280, 'overdue or invalid QQ queue')
    return lanes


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


def handoff_safe(db):
    """A stopped consumer can hand known work to the bridge after its leases expire."""
    if db == DB['qqbot']:
        # The official runtime marks interrupted sends uncertain on startup.
        # Do not replay them or mutate a provider receipt during recovery.
        return query(db, """SELECT count(*) FROM qq_channel.official_queries
            WHERE completed_at IS NULL AND (lease_expires_at>clock_timestamp()
              OR coalesce(request->>'kind','') NOT IN ('character','mplus','raid','guidance',
                                  'battle_summary','battle_good','battle_review'))""") == '0'
    require(db in (DB['candidate'], DB['production']), 'unexpected database')
    blocked = [
        """SELECT 1 FROM ops.job_queue q WHERE q.status IN ('queued','running')
            AND (q.domain!='simc' OR q.command_type!='run_simulation' OR q.aggregate_id IS DISTINCT FROM q.id
              OR (q.status='running' AND q.lease_expires_at>clock_timestamp())
              OR NOT EXISTS (SELECT 1 FROM simc.simulation_jobs j WHERE j.id=q.id
                  AND jsonb_typeof(q.payload_json->'scenario')='object'
                  AND q.payload_json=jsonb_build_object('snapshotId',j.snapshot_id::text,
                      'scenario',q.payload_json->'scenario','scenarioHash',j.scenario_hash,
                      'compilerRevision',j.compiler_revision,'runtimeRevision',j.runtime_revision)))""",
        """SELECT 1 FROM chat.executions WHERE stage='running'
            AND lease_expires_at>clock_timestamp()""",
        """SELECT 1 FROM poe2.jobs WHERE status IN ('queued','running') AND
            (jsonb_typeof(changes_json) IS DISTINCT FROM 'object' OR
             (status='running' AND (lease_expires_at IS NULL OR lease_expires_at>clock_timestamp())))""",
        """SELECT 1 FROM poe2.character_imports WHERE status IN ('fetching','mapping','validating')
            AND (lease_expires_at IS NULL OR lease_expires_at>clock_timestamp())""",
    ]
    if query(db, "SELECT to_regclass('poe2.build_import_requests') IS NOT NULL") == 't':
        blocked.append("""SELECT 1 FROM poe2.build_import_requests WHERE
            (status IN ('reserved','running') AND lease_expires_at>clock_timestamp()) OR
            (status IN ('queued','running') AND
             (jsonb_typeof(payload->'xml') IS DISTINCT FROM 'string' OR
              NOT payload ?& ARRAY['title','game_version','league']))""")
    return query(db, 'SELECT count(*) FROM (' + ' UNION ALL '.join(blocked) + ') blocked') == '0'


def check_pair(target, backend, static=None, *, since=None, fresh=False, official_ready=ready_official):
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
        official_ready(since if since is not None else time.time() - 24)
        if fresh:
            path = Path('/var/lib/chickenbro/qq-official/worker-heartbeat.json')
            official_backlog(path, since)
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


LABEL = r'arch-20261221-[0-9a-f]{16}(?:-[a-z0-9]{1,3})?'


def ancestry(record):
    # A retained site may be several verified releases behind another one.
    seen = set()
    while record is not None:
        label = record['label']
        require(re.fullmatch(LABEL, label) and label not in seen, 'invalid staging lineage')
        seen.add(label)
        yield destinations(label), record['delivery']
        previous = record.get('parentLabel')
        if not previous:
            return
        require(re.fullmatch(LABEL, previous), 'invalid predecessor label')
        record = pinned(ROOT / previous / 'pinned.json', record['parentPin'])
        require(record['label'] == previous, 'predecessor binding changed')


def probe(delivery=None, parent=None, scope='all'):
    require(scope == 'all' or scope in UNITS, 'unknown staging scope')
    initial, bound = {}, {}
    parents = list(ancestry(parent))
    for target in UNITS:
        check_old(target)
        previous, _ = process(UNITS[target][0])
        selected = scope in ('all', target)
        static = OLD_STATIC.get(target)
        key = 'web' if target in PORT else 'qqbot'
        retained = next(((paths, prior) for paths, prior in parents if previous == paths[key]), None)
        if not selected and retained:
            paths, prior = retained
            require(previous.resolve() == previous and inventory(previous) == prior[key], 'retained runtime drift')
            if target in PORT:
                static = paths[target]
                require(static.resolve() == static and inventory(static) == prior[target], 'retained H5 drift')
        elif previous != old(target):
            require(target in PORT and delivery and previous.parent == OLD_WEB.parent
                    and re.fullmatch(LABEL + '-compat', previous.name) and previous.resolve() == previous,
                    'unexpected serving release')
            expected = next((prior['compat'] for paths, prior in parents if previous == paths['compat']),
                            delivery['compat'])
            require(inventory(previous) == expected, 'serving bridge changed')
            if selected:
                bound[target] = expected
        if selected:
            initial[target] = str(previous)
        check_pair(target, previous, static)
        require(config(target), 'no config binding')
        print(target, 'verified serving source, process, environment and release', 'idle', idle(DB[target]))
    require(show('chickenbro-simc-runtime-update', 'ActiveState') == 'inactive', 'engine updater active')
    return initial, bound


def prepare(source, delivery_pin, attempt='', parent_label=None, parent_pin=None, scope='all'):
    require(re.fullmatch(r'[a-z0-9]{0,3}', attempt), 'invalid staging attempt')
    parent = None
    if parent_label is not None:
        require(re.fullmatch(LABEL, parent_label) and parent_pin, 'invalid parent')
        parent = pinned(ROOT / parent_label / 'pinned.json', parent_pin)
        require(parent['label'] == parent_label, 'wrong parent')
    delivery = pinned(source / 'delivery.json', delivery_pin)
    commit = delivery['sourceCommit']
    require(re.fullmatch('[0-9a-f]{40}', commit), 'invalid source commit')
    label = 'arch-20261221-' + delivery_pin[:16] + ('-' + attempt if attempt else '')
    folders = destinations(label)
    state = ROOT / label
    initial, bound = probe(delivery, parent, scope)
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
        if target not in initial:
            continue
        for unit in UNITS[target]:
            raw = dropin(unit).read_text()
            count = 2 if target == 'candidate' else 1
            require(raw.count(initial[target]) == count and 'WorkingDirectory=' + initial[target] in raw,
                    'unexpected override')
            overrides[unit] = [raw, raw.replace(initial[target], str(folders['web' if target == 'candidate' else 'qqbot']))]
            atomic(state / (unit + '.before'), raw.encode())
    backups = recovery(state / 'recovery', folders['web'], label)
    record = {'label':label, 'delivery':delivery, 'deliveryPin':delivery_pin, 'bindings':before, 'overrides':overrides,
              'tools':inventory(TOOLS), 'backups':backups, 'initial':initial, 'initialFiles':bound,
              'parentLabel':parent_label, 'parentPin':parent_pin}
    require(before == {t: config(t) for t in UNITS}, 'configuration changed while preparing')
    path = state / 'pinned.json'
    atomic(path, json.dumps(record, sort_keys=True).encode())
    print('prepared', label, digest(path), flush=True)


class Release:
    def __init__(self, label, pin, target, mode='release'):
        retry = re.fullmatch(r'retry([1-9][0-9]{0,2})', mode)
        require(mode == 'release' or retry or (mode == 'drill' and target == 'candidate'), 'invalid release mode')
        require(re.fullmatch(LABEL, label) and target in DB, 'wrong release or target')
        self.root = ROOT / label
        self.record = pinned(self.root / 'pinned.json', pin)
        self.pin = pin
        require(self.record['label'] == label and self.record['tools'] == inventory(TOOLS), 'launcher changed')
        require(target in self.record['initial'], 'target outside staged scope')
        self.target = target
        self.db = DB[target]
        self.units = UNITS[target]
        self.paths = destinations(label)
        self.key = 'qqbot' if target == 'qqbot' else 'web'
        self.backend = self.paths[self.key]
        self.static = self.paths.get(target) if target in PORT else None
        self.state = self.root / (target if mode == 'release' else target + '-' + mode)
        self.pairs = {self.db: self.units}
        self.initial = Path(self.record['initial'][target])
        self.previous = self.initial
        predecessor = None
        if mode == 'drill':
            require(not (self.root / target / 'started.json').exists(), 'cannot drill after release')
        elif retry:
            index = int(retry[1])
            predecessor = self.root / (target if index == 1 else f'{target}-retry{index-1}')
        elif target == 'candidate' and (self.root / 'candidate-drill/started.json').exists():
            predecessor = self.root / 'candidate-drill'
        if predecessor:
            require((predecessor/'started.json').is_file() and (predecessor/'recovered.json').is_file(),
                    'previous attempt has no verified recovery')
            start = json.loads((predecessor/'started.json').read_bytes())
            require(start['pin'] == pin and start['target'] == target, 'different previous attempt')
            self.load_recovery(predecessor)
        self.state.mkdir(mode=0o700, exist_ok=True)
        if (self.state/'recovered.json').exists():
            self.load_recovery(self.state)

    def load_recovery(self, folder):
        prior = json.loads((folder / 'recovered.json').read_bytes())
        require(prior['pin'] == self.pin and prior['target'] == self.target
                and Path(prior['backend']) in self.allowed_previous(), 'previous recovery not bound')
        self.previous = Path(prior['backend'])

    def allowed_previous(self):
        return {self.initial, self.paths['compat']} if self.target in PORT else {self.initial}

    def override_for(self, unit, backend):
        prior, after = self.record['overrides'][unit]
        if backend == self.backend:
            return after.encode()
        require(backend in self.allowed_previous(), 'unknown override destination')
        return prior.replace(str(self.initial), str(backend)).encode()

    def validate_channel(self):
        check_channel()

    def wait_channel(self, since):
        ready_official(since)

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
                expected = (self.record['initialFiles'][self.target] if folder == self.initial else
                            self.record['delivery']['compat'])
                require(folder.resolve() == folder and inventory(folder) == expected,
                        'rollback package changed')
        if not rollback:
            for k in {self.key, self.target}:
                require(self.paths[k].resolve() == self.paths[k] and
                        inventory(self.paths[k]) == self.record['delivery'][k], 'new release files changed')
            backup = self.record['backups'][self.target]
            require(backup['verified'] and digest(self.root/'recovery'/(self.target+'.dump')) == backup['sha256'],
                    'unverified recovery')
        if self.target == 'qqbot':
            self.validate_channel()

    def verify(self, new):
        self.check_paths(new)
        self.material(not new)
        if new:
            mark = json.loads((self.state/'activated.json').read_bytes())
            require(mark['pin'] == self.pin and mark['pids'] == [pid(u) for u in self.units],
                    'active identity changed since cutover')
        check_pair(self.target, self.backend if new else self.previous,
                   self.static if new else OLD_STATIC.get(self.target),
                   since=mark['since'] if new else None, fresh=new, official_ready=self.wait_channel)

    def start(self, new):
        def validate():
            self.check_bindings()
            for path, body in self.overrides(new).items():
                require(not path.is_symlink() and path.read_bytes() == body, 'unexpected unit before start')
            if self.target == 'production':
                require(APP.resolve() == (self.backend if new else self.previous), 'unexpected backend before start')
            if self.target == 'qqbot':
                self.validate_channel()
        validate()
        if self.target != 'production':
            service('daemon-reload')
            validate()
        started = time.time()
        service('start', *self.units)
        if self.target in PORT:
            ready(PORT[self.target], partial=self.target == 'candidate')
        else:
            self.wait_channel(started)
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

    def pause_official(self):
        # The gateway consumes its own work. The second unit only monitors
        # queues, so never wait for a late arrival with the gateway stopped.
        def resume():
            self.check_paths(False)
            self.validate_channel()
            started = time.time()
            service('start', *self.units)
            self.wait_channel(started)
            self.verify(False)

        for _ in range(3):
            drain(self.db, idle, timeout=300)
            self.check_paths(False)
            self.validate_channel()
            try:
                service('stop', self.units[0])
                if idle(self.db):
                    service('stop', *self.units[1:])
                    require(stopped(self.pairs, idle), 'unexpected official work')
                    return resume
            except BaseException:
                resume()
                raise
            resume()
        raise RuntimeError('official gateway busy, previous service restored')

    def recover(self):
        # Never wait for an unavailable consumer to empty its own queue.
        # Stop all writers first, then wait for any leases they held to expire.
        # Interrupted recovery remains restartable from started.json.
        self.material(True)
        self.check_recoverable()
        service('stop', self.units[0])
        service('stop', *self.units[1:])
        require(stopped(self.pairs, lambda _: True), 'service still running during recovery')
        drain(self.db, handoff_safe, timeout=640)
        self.restore()

    def restore(self):
        self.material(True)
        self.check_recoverable()
        require(stopped(self.pairs, handoff_safe), 'recovery requires stopped consumers and safe leases')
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
        atomic(self.state/'recovered.json', json.dumps({'pin':self.pin, 'target':self.target, 'at':time.time(),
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
        require(action in ('preflight', 'apply', 'rollback', 'check-recovery','reconcile'), 'invalid action')
        rolling = action in ('rollback','check-recovery')
        self.material(rolling)
        if rolling:
            self.check_recoverable()
            if action == 'check-recovery':
                print(self.target, 'recovery paths, tools and configuration bound')
                return
        else:
            self.verify(False)
            require(not (self.state/'started.json').exists(), 'attempt already recorded')
            gate = self.state / 'preflight.json'
            if action in ('preflight','reconcile'):
                count = inactive_work(self.db)
                print(self.target, 'unsettled terminal records', count, flush=True)
                if action == 'reconcile':
                    require(self.target in PORT, 'SimC repair requires a Web target')
                    if count:
                        fixed = reconcile(self.target, self.backend)
                        print(self.target, 'closed simulations', fixed, 'remaining', inactive_work(self.db), flush=True)
                    return
                require(count == 0, 'check disabled queries' if self.target == 'qqbot'
                        else 'reconcile terminal SimC commands before preflight')

                require(idle(self.db), 'active work during preflight')
                atomic(gate, json.dumps({'pin':self.pin,'time':time.time(),
                       'pids':[pid(u) for u in self.units]}).encode())
                print(self.target, 'preflight passed')
                return
            prior = json.loads(gate.read_bytes())
            require(prior['pin'] == self.pin and 0 <= time.time()-prior['time'] <= 900
                    and [pid(u) for u in self.units] == prior['pids'], 'preflight stale')
        def peers():
            # A simultaneous outage on another site must not prevent this site's
            # recovery. Still detect changes to unrelated units across the switch.
            other = [u for target in UNITS if target != self.target for u in UNITS[target]]
            if rolling:
                return {u: tuple(show(u, field) for field in ('ActiveState','MainPID','ControlPID')) for u in other}
            return {u: pid(u) for u in other}

        other = peers()

        def stop():
            self.check_recoverable()
            if self.target == 'qqbot':
                return self.pause_official()
            return pause(self.pairs, idle, before_start=self.check_bindings)

        def safe():
            self.check_bindings()
            return stopped(self.pairs, idle)

        if rolling:
            self.recover()
        else:
            # Persist the attempt before ingress can stop. Even an interrupted
            # first pause now has a pinned recovery path.
            atomic(self.state/'started.json', json.dumps({'pin':self.pin, 'target':self.target,
                                                        'at':time.time()}).encode())
            fence(stop, safe)
            try:
                self.forward()
            except BaseException:
                self.recover()
                raise
        require(other == peers(), 'unrelated service changed')


class RemainingGroupRecovery(Release):
    """Operator-only rollback if a provider removal interrupted a two-group cutover."""
    def run(self, action):
        require(self.target == 'qqbot' and self.previous == OLD_QQ and
                action in ('check-recovery', 'rollback', 'previous'), 'only prior official release may recover')
        super().run(action)

    def validate_channel(self):
        # The original bindings and credentials are still pinned. Never change a
        # revocation, re-enable a principal, or pass an identifier on the CLI.
        bindings = pinned(CHANNEL, CHANNEL_SHA)['approvedGroupBindings']
        require(set(bindings) == {'1127827451','699343722'}, 'unknown original groups')
        row = query(self.db, """SELECT json_build_array(r.group_id,min(p.group_id))
            FROM qq_channel.official_group_revocations r JOIN qq_channel.principals p
              ON p.bot_id=r.bot_id AND p.enabled AND p.group_id<>r.group_id
            WHERE (SELECT count(*) FROM qq_channel.official_group_revocations)=1
              AND NOT EXISTS (SELECT 1 FROM qq_channel.principals x WHERE x.enabled
                    AND (x.bot_id<>r.bot_id OR x.group_id=r.group_id))
              AND NOT EXISTS (SELECT 1 FROM qq_channel.inbox i
                    LEFT JOIN qq_channel.outbox o ON o.inbox_id=i.id
                    LEFT JOIN qq_channel.official_queries q ON q.inbox_id=i.id
                    WHERE i.group_id=r.group_id AND (i.state IN ('pending','running')
                       OR o.state IN ('pending','sending') OR (q.inbox_id IS NOT NULL AND q.completed_at IS NULL)))
            GROUP BY r.bot_id,r.group_id HAVING count(DISTINCT p.group_id)=1""")
        pair = json.loads(row or 'null')
        require(isinstance(pair, list) and len(pair) == 2 and len(set(pair)) == 2 and
                set(pair) == set(bindings.values()), 'revoked group not isolated or remaining scope unknown')

    def wait_channel(self, since):
        # The old heartbeat counts configured bindings, not effective access.
        self.validate_channel()
        end = time.monotonic() + 80
        while time.monotonic() < end:
            info = json.loads(QQ_HEALTH.read_bytes())
            if (info.get('gatewayReady') is True and info['observedAt'] > since and
                    0 <= time.time()-info['observedAt'] < 25 and info['runtimeRevision'] == REVISION):
                require(info['allowedGroupCount'] == 2 and info['queryOnly'] is True and
                        info['guidanceModelEnabled'] is True and info['guidanceToolAccess'] is False,
                        'previous official policy mismatch')
                self.validate_channel()
                print('qqbot previous policy verified, one effective group, revocation retained')
                return
            time.sleep(2)
        raise RuntimeError('previous gateway not ready after group removal')


def main(action, *args):
    require(os.geteuid() == 0 and __debug__, 'root with Python assertions required')
    os.umask(0o077)
    with locks():
        if action == 'probe':
            probe()
        elif action == 'prepare':
            source, pin, *attempt = args
            prepare(Path(source), pin, *attempt)
        elif action.endswith('-remaining'):
            RemainingGroupRecovery(*args).run(action.removesuffix('-remaining'))
        else:
            Release(*args).run(action)


if __name__ == '__main__':
    main(*sys.argv[1:])
