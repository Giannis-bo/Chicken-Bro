"""Activate or restore the Web and official services after one verified configuration cleanup."""
import json
import os
from pathlib import Path
import re
import sys
import time

import deploy as d
from deploy import require

PARENT = 'arch-20261221-8ae8eb63a653bfd4-q'
PARENT_PIN = '8de7274d5dd8903db35ffa52a3066fcdda1113fddb79034da3ec3efb15fbc574'
PARENT_DELIVERY = '8ae8eb63a653bfd407f3c436b4d18835139aa7519a9770e5d4dba548046a0035'
ORIGINAL = d.destinations(PARENT)
STATIC_PARENT = 'arch-20261221-b98c825f666801c5-a'
ORIGINAL.update({key: d.destinations(STATIC_PARENT)[key] for key in d.PORT})
CONFIG = Path('/var/lib/chickenbro-maintenance-20261221/config2')
CONFIG_PLAN = '308eb14f1e3100adf441ce4be18b592e2ca48a9d92ae7c803a5087f1707a47e2'
CONFIG_RESULT = 'cc1324a42c8aaca27c8d62f116ebccab627876b9fdf9162226cd0600ef8eda3c'


def prior():
    record = d.pinned(d.ROOT / PARENT / 'pinned.json', PARENT_PIN)
    require(record['label'] == PARENT and record['deliveryPin'] == PARENT_DELIVERY,
            'previous release binding changed')
    require(CONFIG.resolve() == CONFIG and CONFIG.stat().st_uid == 0 and not CONFIG.stat().st_mode & 0o077,
            'wrong configuration recovery root')
    plan = d.pinned(CONFIG / 'plan.json', CONFIG_PLAN)
    result = d.pinned(CONFIG / 'result.json', CONFIG_RESULT)
    require(result['plan'] == CONFIG_PLAN and plan['parent'] == result['parent'] == PARENT_PIN
            and d.digest(CONFIG / 'originals.tar') == plan['backup']
            and result['bindings']['qqbot'] == record['bindings']['qqbot'],
            'configuration cleanup changed')
    return dict(record, bindings=result['bindings'])


def exact(folder, files):
    require(folder.resolve() == folder and d.inventory(folder) == files, 'release file drift')


def previous_check(target, parent):
    key = 'web' if target in d.PORT else 'qqbot'
    backend = ORIGINAL[key]
    static = ORIGINAL[target] if target in d.PORT else None
    exact(backend, parent['delivery'][key])
    if static:
        exact(static, parent['delivery'][target])
    require(d.config(target) == parent['bindings'][target], 'environment drift before staging')
    require(d.show('chickenbro-simc-runtime-update', 'ActiveState') == 'inactive', 'engine update active')
    mark = json.loads((d.ROOT / PARENT / target / 'activated.json').read_bytes())
    require(mark['pin'] == PARENT_PIN and mark['pids'] == [d.pid(u) for u in d.UNITS[target]],
            'prior process no longer current')
    d.check_pair(target, backend, static, fresh=True)
    for unit in d.UNITS[target] if target != 'production' else ():
        file = d.dropin(unit)
        require(not file.is_symlink() and file.read_text() == parent['overrides'][unit][1],
                'prior unit overrides changed')
    print(target, 'prior release and configuration checked', flush=True)
    return str(backend)


def stage_tree(source, dst, files):
    exact(source, files)
    require(dst.parent.resolve() == dst.parent and not dst.exists(), 'existing release path')
    dst.mkdir(mode=0o755)
    dst.chmod(0o755)
    for name, sha in files.items():
        path = dst / name
        src = source / name
        require(re.fullmatch('[a-zA-Z0-9._/-]+', name) and path.resolve() == path and path.is_relative_to(dst)
                and src.resolve() == src and d.digest(src) == sha, 'source path changed')
        path.parent.mkdir(parents=True, exist_ok=True)
        d.atomic(path, src.read_bytes(), 0o644)
    for path in dst.rglob('*'):
        if path.is_dir():
            path.chmod(0o755)
    exact(dst, files)


def prepare(source, digest):
    require(source.resolve() == source and source.is_relative_to(Path('/var/tmp')), 'wrong delivery location')
    delivery = d.pinned(source / 'delivery.json', digest)
    parent = prior()
    require(delivery['parentDelivery'] == PARENT_DELIVERY
            and re.fullmatch('[0-9a-f]{40}', delivery['sourceCommit'])
            and all(delivery[t] == parent['delivery'][t] for t in d.PORT), 'H5 or parent changed')
    label = 'arch-20261221-' + digest[:16] + '-m'
    require(re.fullmatch(d.LABEL, label) and d.ROOT.resolve() == d.ROOT and d.ROOT.stat().st_uid == 0
            and not d.ROOT.stat().st_mode & 0o077, 'invalid private storage')
    initial = {t: previous_check(t, parent) for t in d.UNITS}
    state = d.ROOT / label
    state.mkdir(mode=0o700)
    destinations = d.destinations(label)
    for key in ('web', 'qqbot'):
        stage_tree(source / key, destinations[key], delivery[key])
    overrides = {}
    for target in ('candidate', 'qqbot'):
        for unit in d.UNITS[target]:
            before = d.dropin(unit).read_text()
            require(before == parent['overrides'][unit][1] and 'WorkingDirectory=' + initial[target] in before
                    and before.count(initial[target]) == (2 if target == 'candidate' else 1),
                    'working directory not pinned')
            after = before.replace(initial[target], str(destinations['web' if target == 'candidate' else 'qqbot']))
            overrides[unit] = [before, after]
            d.atomic(state / (unit + '.before'), before.encode())
    backups = d.recovery(state / 'recovery', destinations['web'], label)
    for target in d.UNITS:
        saved = backups[target]
        require(saved['verified'] and not saved['migrations'] and
                saved['installedBefore'] == (target in d.PORT), 'unexpected schema')
        previous_check(target, parent)
    record = dict(label=label, delivery=delivery, deliveryPin=digest, initial=initial,
                  bindings=parent['bindings'], tools=d.inventory(d.TOOLS), overrides=overrides,
                  backups=backups, parentLabel=PARENT, parentPin=PARENT_PIN, configPin=CONFIG_RESULT)
    path = state / 'pinned.json'
    d.atomic(path, json.dumps(record, sort_keys=True).encode())
    print('prepared', label, d.digest(path), flush=True)


class Patch(d.Release):
    def __init__(self, label, pin, target, mode='release'):
        super().__init__(label, pin, target, mode)
        require(self.record['parentPin'] == PARENT_PIN and self.record['parentLabel'] == PARENT
                and self.initial == ORIGINAL[self.key] and self.previous == self.initial,
                'wrong previous release')
        self.static = ORIGINAL[target] if target in d.PORT else None
        # The previous Web runtime already understands migration 0022. Restore
        # that exact tree even when the inherited rollback sees it installed.
        self.paths['compat'] = self.initial

    def allowed_previous(self):
        return {self.initial}

    def links(self, new):
        if self.target == 'production':
            return {d.APP: self.backend if new else self.initial}
        return {}

    def material(self, rollback):
        self.check_bindings()
        require(d.digest(d.CLI / 'bin/codex') == d.CLI_HASH, 'model runtime changed')
        original = prior()['delivery']
        exact(self.initial, original[self.key])
        if self.static:
            require(d.STATIC[self.target].resolve() == self.static, 'static site changed')
            exact(self.static, original[self.target])
        else:
            self.validate_channel()
        if not rollback:
            exact(self.backend, self.record['delivery'][self.key])
            backup = self.record['backups'][self.target]
            require(backup['verified'] and backup['migrations'] == 0
                    and d.digest(self.root / 'recovery' / (self.target + '.dump')) == backup['sha256'],
                    'unverified backup')

    def verify(self, new):
        self.check_paths(new)
        self.material(not new)
        since = None
        if new:
            mark = json.loads((self.state / 'activated.json').read_bytes())
            require(mark['pin'] == self.pin and mark['pids'] == [d.pid(u) for u in self.units],
                    'active process changed')
            since = mark['since']
        d.check_pair(self.target, self.backend if new else self.initial, self.static,
                     since=since, fresh=new, official_ready=self.wait_channel)
        if self.target == 'qqbot':
            info = json.loads(d.QQ_HEALTH.read_bytes())
            require(info['defaultReplyPresentation'] == 'bounded-model-guidance-v3',
                    'wrong active guidance policy')

    def forward(self):
        self.check_paths(False)
        require(d.stopped(self.pairs, d.idle), 'pending jobs before mutation')
        self.material(False)
        for path, body in self.overrides(True).items():
            require(not path.is_symlink() and path.read_bytes() == self.overrides(False)[path],
                    'unexpected override at switch')
            d.atomic(path, body, 0o644)
        if self.target == 'production':
            d.point(d.APP, self.initial, self.backend)
        started = self.start(True)
        mark = {'pin': self.pin, 'since': started, 'pids': [d.pid(u) for u in self.units]}
        d.atomic(self.state / 'activated.json', json.dumps(mark).encode())
        self.verify(True)
        print(self.target, 'runtime switch verified with unchanged H5 and schema', flush=True)


class RemainingGroup(Patch):
    """Recovery only. Respect a provider removal that occurred during cutover."""
    validate_channel = d.RemainingGroupRecovery.validate_channel
    wait_channel = d.RemainingGroupRecovery.wait_channel

    def run(self, action):
        require(self.target == 'qqbot' and action in ('rollback', 'check-recovery', 'previous'),
                'only official recovery permitted')
        super().run(action)


def main(action, *args):
    os.umask(0o077)
    with d.locks():
        if action == 'probe':
            parent = prior()
            for target in d.UNITS:
                previous_check(target, parent)
        elif action == 'prepare':
            source, digest = args
            prepare(Path(source), digest)
        else:
            restricted = action.endswith('-remaining')
            action = action.removesuffix('-remaining')
            require(action in ('preflight', 'apply', 'rollback', 'check-recovery', 'verify', 'previous'),
                    'unsupported operation')
            cls = RemainingGroup if restricted else Patch
            cls(*args).run(action)


if __name__ == '__main__':
    main(*sys.argv[1:])
