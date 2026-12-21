"""One-pair release of guarded QQBot systemd units. Run from pinned root-owned tools."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import deploy as d
import deploy_patch as previous
import recover_databases
from deploy import require

PARENT = 'arch-20261221-456a9464bce445b6-m'
PARENT_PIN = '48e4f17b569de6823d290166865b228aad1192c732abd939c5f39f5a6252babe'
PARENT_DELIVERY = '456a9464bce445b623637995c884bf3b145b82ddfdc5a4b0dd98b07c4a262125'
INITIAL = d.destinations(PARENT)['qqbot']
SYSTEMD = Path('/etc/systemd/system')


def unit_path(name):
    return SYSTEMD / (name + '.service')


def packaged(unit):
    return 'server/qq-official/' + unit + '.service'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def parent():
    data = d.pinned(d.ROOT / PARENT / 'pinned.json', PARENT_PIN)
    require(data['label'] == PARENT and data['deliveryPin'] == PARENT_DELIVERY, 'wrong official predecessor')
    return data


def delta(delivery, old):
    require(delivery['parentDelivery'] == PARENT_DELIVERY
            and re.fullmatch('[0-9a-f]{40}', delivery['sourceCommit']), 'wrong checkout')
    after, before = delivery['qqbot'], old['delivery']['qqbot']
    require(after.keys() == before.keys()
            and {k for k in after if after[k] != before[k]} == {packaged(u) for u in d.QQ_UNITS},
            'only official service templates can change')


def checked_file(path):
    require(path.resolve() == path and path.is_file() and path.stat().st_uid == path.stat().st_gid == 0
            and (path.stat().st_mode & 0o7777) == 0o644, 'unexpected unit path, owner or permissions')
    return path.read_bytes()


def check_current(old):
    previous.exact(INITIAL, old['delivery']['qqbot'])
    mark = json.loads((d.ROOT / PARENT / 'qqbot/activated.json').read_bytes())
    require(mark['pin'] == PARENT_PIN and mark['pids'] == [d.pid(u) for u in d.QQ_UNITS],
            'official pair replaced')
    require(d.config('qqbot') == old['bindings']['qqbot'], 'official configuration drift')
    for unit in d.QQ_UNITS:
        require(d.show(unit, 'FragmentPath') == str(unit_path(unit))
                and d.show(unit, 'WorkingDirectory') == str(INITIAL)
                and d.show(unit, 'NeedDaemonReload') == 'no'
                and checked_file(d.dropin(unit)) == old['overrides'][unit][1].encode(),
                'unexpected official override or effective path')
    d.check_channel()
    d.check_pair('qqbot', INITIAL, None, fresh=True)


def backup_units(state):
    files = [unit_path(u) for u in d.QQ_UNITS]
    archive = state / 'systemd.tar'
    restored = state / 'restored'
    restored.mkdir(mode=0o700)
    subprocess.run(['tar', '-C', SYSTEMD, '-cpf', archive, *[p.name for p in files]], check=True)
    subprocess.run(['tar', '-C', restored, '-xpf', archive], check=True)
    for file in files:
        require(checked_file(restored / file.name) == checked_file(file), 'unit restore comparison failed')
    return d.digest(archive)


def backup_official(state, label):
    # The verified recovery implementation iterates its module-local database mapping.
    # Scope this one-shot invocation to the official database and leave deploy.DB unchanged.
    prior = recover_databases.DB
    try:
        recover_databases.DB = {'qqbot': d.DB['qqbot']}
        backups = recover_databases.recovery(state / 'recovery', INITIAL, label)
    finally:
        recover_databases.DB = prior
    require(set(backups) == {'qqbot'} and backups['qqbot']['verified']
            and backups['qqbot']['migrations'] == 0, 'official recovery did not match')
    return backups


def prepare(source, pin):
    require(source.is_absolute() and source.resolve() == source and source.is_relative_to(Path('/var/tmp')),
            'unexpected staging root')
    delivery = d.pinned(source / 'delivery.json', pin)
    old = parent()
    delta(delivery, old)
    check_current(old)
    label = 'arch-20261221-' + pin[:16] + '-u'
    state = d.ROOT / label
    require(d.ROOT.resolve() == d.ROOT and d.ROOT.stat().st_uid == 0 and not d.ROOT.stat().st_mode & 0o077,
            'private root required')
    state.mkdir(mode=0o700)
    backend = d.destinations(label)['qqbot']
    previous.stage_tree(source / 'qqbot', backend, delivery['qqbot'])
    overrides = {}
    base = {}
    for unit in d.QQ_UNITS:
        current = old['overrides'][unit][1]
        require(current.count(str(INITIAL)) == 1 and 'WorkingDirectory=' + str(INITIAL) in current,
                'missing explicit work directory')
        overrides[unit] = [current, current.replace(str(INITIAL), str(backend))]
        before = checked_file(unit_path(unit)).decode()
        after = checked_file(backend / packaged(unit)).decode()
        guard = 'ConditionFileNotEmpty=' + str(d.dropin(unit))
        require(guard in after.split('[Service]')[0].splitlines() and 'WorkingDirectory=' not in after,
                'missing release guard')
        expected = [s for s in before.splitlines() if not s.startswith(('WorkingDirectory=', 'Description='))]
        require([s for s in after.splitlines() if not s.startswith('Description=') and s != guard] == expected,
                'unexpected change to service behavior')
        base[unit] = [before, after]
    subprocess.run(['systemd-analyze', 'verify', *(backend / packaged(u) for u in d.QQ_UNITS)], check=True)
    archive = backup_units(state)
    backups = backup_official(state, label)
    check_current(old)
    previous.exact(backend, delivery['qqbot'])
    record = dict(label=label, delivery=delivery, deliveryPin=pin, initial={'qqbot': str(INITIAL)},
                  bindings={'qqbot': old['bindings']['qqbot']}, overrides=overrides, templates=base,
                  tools=d.inventory(d.TOOLS), unitArchive=archive, backups=backups,
                  parentLabel=PARENT, parentPin=PARENT_PIN)
    out = state / 'pinned.json'
    d.atomic(out, json.dumps(record, sort_keys=True).encode())
    print('prepared', label, d.digest(out), flush=True)


class Official(previous.Patch):
    def __init__(self, label, pin, target):
        require(target == 'qqbot', 'official target only')
        d.Release.__init__(self, label, pin, target)
        require(self.record['parentPin'] == PARENT_PIN and self.record['parentLabel'] == PARENT
                and self.initial == self.previous == INITIAL, 'wrong predecessor')
        delta(self.record['delivery'], parent())
        self.static = None

    def overrides(self, new):
        return {**super().overrides(new),
                **{unit_path(u): self.record['templates'][u][int(new)].encode() for u in self.units}}

    def check_bindings(self):
        # A crash may leave either version of each file on disk. check_paths and
        # start require the complete matching set before any service is started.
        binding = dict(self.record['bindings'][self.target])
        for unit in self.units:
            path = unit_path(unit)
            data = checked_file(path)
            before, after = (x.encode() for x in self.record['templates'][unit])
            require(binding[str(path)] == digest(before) and data in (before, after)
                    and digest(after) == self.record['delivery']['qqbot'][packaged(unit)]
                    and checked_file(d.dropin(unit)) in [s.encode() for s in self.record['overrides'][unit]],
                    'unrecognized official unit or override')
            binding[str(path)] = digest(data)
        require(binding == d.config(self.target) and d.show('chickenbro-simc-runtime-update', 'ActiveState') == 'inactive',
                'official service configuration drift')

    def material(self, rollback):
        self.check_bindings()
        require(d.digest(d.CLI / 'bin/codex') == d.CLI_HASH, 'model runtime drift')
        previous.exact(self.initial, parent()['delivery']['qqbot'])
        require(d.digest(self.root / 'systemd.tar') == self.record['unitArchive'], 'unit recovery changed')
        for unit in self.units:
            require(checked_file(self.root / 'restored' / unit_path(unit).name)
                    == self.record['templates'][unit][0].encode(), 'original unit changed')
        self.validate_channel()
        if not rollback:
            previous.exact(self.backend, self.record['delivery']['qqbot'])
            backup = self.record['backups']['qqbot']
            require(backup['verified'] and not backup['migrations']
                    and d.digest(self.root / 'recovery/qqbot.dump') == backup['sha256'], 'backup drift')

    def restore(self):
        self.material(True)
        self.check_recoverable()
        require(d.stopped(self.pairs, d.handoff_safe), 'official services must be stopped')
        for unit in self.units:
            path = unit_path(unit)
            before, after = (x.encode() for x in self.record['templates'][unit])
            actual = checked_file(path)
            require(actual in (before, after), 'unexpected service at restore')
            if actual != before:
                d.atomic(path, before, 0o644)
        # The inherited recovery restores both overrides, reloads the service
        # manager, starts the exact prior runtime and verifies gateway readiness.
        super().restore()

    def verify(self, new):
        super().verify(new)
        for unit in self.units:
            require(d.show(unit, 'WorkingDirectory') == str(self.backend if new else self.initial)
                    and d.show(unit, 'NeedDaemonReload') == 'no', 'effective unit mismatch')


class Remaining(Official):
    validate_channel = d.RemainingGroupRecovery.validate_channel
    wait_channel = d.RemainingGroupRecovery.wait_channel

    def run(self, action):
        require(action in ('rollback', 'check-recovery', 'previous'), 'only recovery permitted')
        super().run(action)


def main(action, *args):
    require(os.geteuid() == 0 and __debug__, 'root and assertions required')
    os.umask(0o077)
    with d.locks():
        if action == 'prepare':
            source, pin = args
            prepare(Path(source), pin)
        elif action in ('guidance', 'observe'):
            from accept_patch import guidance, observe
            release = Official(*args)
            release.verify(True)
            (guidance if action == 'guidance' else observe)(release)
        else:
            cls = Remaining if action.endswith('-remaining') else Official
            action = action.removesuffix('-remaining')
            require(action in ('preflight', 'apply', 'verify', 'rollback', 'check-recovery', 'previous'),
                    'unsupported action')
            cls(*args).run(action)


if __name__ == '__main__':
    main(*sys.argv[1:])
