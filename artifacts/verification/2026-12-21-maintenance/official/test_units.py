"""Exercise partial cutovers using private temporary files and no service or network calls."""
from itertools import product
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import deploy as d
import deploy_units as u


class UnitRecovery(unittest.TestCase):
    def replace(self, target, field, value):
        p = patch.object(target, field, value)
        p.start()
        self.addCleanup(p.stop)

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.replace(u, 'SYSTEMD', self.root)
        self.replace(d, 'dropin', lambda unit: self.root / (unit + '.conf'))
        self.replace(u, 'checked_file', lambda p: p.read_bytes())
        self.replace(d, 'atomic', lambda p, data, *_: p.write_bytes(data))
        self.replace(d, 'stopped', lambda *args: True)
        self.replace(d, 'show', lambda *args: 'inactive')
        self.replace(d, 'service', self.fail)
        self.replace(d, 'config', lambda target: {
            **{str(u.unit_path(unit)): u.digest(u.unit_path(unit).read_bytes()) for unit in d.QQ_UNITS},
            'independent': 'same',
        })
        r = self.release = u.Official.__new__(u.Official)
        r.target = r.key = 'qqbot'
        r.units = d.QQ_UNITS
        r.state = self.root
        r.initial = r.previous = self.root / 'before'
        r.backend = self.root / 'after'
        r.pin = '2' * 64
        r.pairs = {d.DB['qqbot']: r.units}
        r.record = dict(templates={x: ['base-old-' + x, 'base-new-' + x] for x in r.units},
                        overrides={x: ['conf-old-' + x, 'conf-new-' + x] for x in r.units})
        for path, body in r.overrides(False).items():
            path.write_bytes(body)
        r.record['bindings'] = {r.target: d.config(r.target)}
        r.record['delivery'] = {r.target: {u.packaged(x): u.digest(r.overrides(True)[u.unit_path(x)])
                                           for x in r.units}}
        (r.state / 'started.json').write_text(json.dumps(dict(pin=r.pin, target=r.target)))
        r.start = lambda new: self.assertFalse(new)
        r.verify = r.check_paths
        r.material = lambda *_: r.check_bindings()

    def test_every_partial_set_has_a_checked_recovery(self):
        r = self.release
        old, new = r.overrides(False), r.overrides(True)
        self.assertEqual(len(new), 4)
        for subset in product((False, True), repeat=4):
            with self.subTest(subset=subset):
                for path, use_new in zip(new, subset):
                    path.write_bytes((new if use_new else old)[path])
                if not all(subset):
                    with self.assertRaises(RuntimeError):
                        r.check_paths(True)
                if any(subset):
                    with self.assertRaises(RuntimeError):
                        r.check_paths(False)
                r.restore()
                self.assertEqual({p: p.read_bytes() for p in old}, old)
                (self.root / 'recovered.json').unlink()

    def test_foreign_file_or_binding_is_not_overwritten(self):
        r = self.release
        for file, data in r.overrides(False).items():
            file.write_bytes(b'foreign')
            with self.assertRaises(RuntimeError):
                r.restore()
            self.assertEqual(file.read_bytes(), b'foreign')
            file.write_bytes(data)
        r.record['bindings']['qqbot']['independent'] = 'different'
        with self.assertRaises(RuntimeError):
            r.restore()

    def test_recovery_requires_stopped_pair_and_recorded_attempt(self):
        r = self.release
        for p, body in r.overrides(True).items():
            p.write_bytes(body)
        self.replace(d, 'stopped', lambda *_: False)
        with self.assertRaises(RuntimeError):
            r.restore()
        r.check_paths(True)
        (self.root / 'started.json').unlink()
        with self.assertRaises(RuntimeError):
            r.check_recoverable()

    def test_no_web_targets_or_forward_remaining_group_deployments(self):
        for t in d.PORT:
            with self.assertRaises(RuntimeError):
                u.Official('no', 'no', t)
        with self.assertRaises(RuntimeError):
            u.Remaining.__new__(u.Remaining).run('apply')

    def test_package_delta_is_restricted_to_two_templates(self):
        initial = {u.packaged(x): 'old' for x in d.QQ_UNITS}
        initial['server/app/worker/main.py'] = 'same'
        before = {'delivery': {'qqbot': initial}}
        after = {**initial, **{u.packaged(x): 'new' for x in d.QQ_UNITS}}
        delivery = {'sourceCommit': 'b'*40, 'parentDelivery': u.PARENT_DELIVERY, 'qqbot': after}
        u.delta(delivery, before)
        after['server/app/worker/main.py'] = 'other'
        with self.assertRaises(RuntimeError):
            u.delta(delivery, before)

    def test_recovery_database_scope_is_restored_on_failure(self):
        original = u.recover_databases.DB
        def fail(*args):
            self.assertEqual(u.recover_databases.DB, {'qqbot': d.DB['qqbot']})
            self.assertIs(d.DB, original)
            raise RuntimeError('test')
        self.replace(u.recover_databases, 'recovery', fail)
        with self.assertRaisesRegex(RuntimeError, 'test'):
            u.backup_official(self.root, 'test')
        self.assertIs(u.recover_databases.DB, original)


if __name__ == '__main__':
    unittest.main()
