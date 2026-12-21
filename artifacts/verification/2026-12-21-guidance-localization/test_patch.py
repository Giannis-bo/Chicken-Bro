"""Failure paths without running services, external tools or a database."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import deploy as d
import deploy_patch as release


class Safety(unittest.TestCase):
    label = 'arch-20261221-1234567809abcdef-q'

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.tools = self.root / 'tools'
        self.tools.mkdir()
        self.directory = self.root / self.label
        self.directory.mkdir()
        self.record = {'parentPin': release.PARENT_PIN, 'parentLabel': release.PARENT,
                       'label': self.label, 'tools': {},
                       'initial': {t:str(release.ORIGINAL['web' if t in d.PORT else t]) for t in d.UNITS}}
        self.replace(d, 'ROOT', self.root)
        self.replace(d, 'TOOLS', self.tools)
        for name in ('service', 'point', 'migrate', 'recovery', 'query', 'check_pair', 'stopped',
                     'check_channel', 'dropin', 'pid', 'process', 'show'):
            self.replace(d, name, Mock(side_effect=AssertionError(name)))
        self.seal()

    def replace(self, obj, name, new):
        context = patch.object(obj, name, new)
        context.start()
        self.addCleanup(context.stop)

    def seal(self):
        raw = json.dumps(self.record).encode()
        (self.directory / 'pinned.json').write_bytes(raw)
        self.pin = hashlib.sha256(raw).hexdigest()

    def test_only_this_parent_and_tool_set_can_activate(self):
        for target in d.UNITS:
            current = release.Patch(self.label, self.pin, target)
            self.assertEqual(current.allowed_previous(), {current.initial})
            self.assertEqual(current.paths['compat'], current.initial)
            self.assertEqual(current.links(False), {d.APP:current.initial} if target == 'production' else {})
            self.assertEqual(current.static, release.ORIGINAL[target] if target in d.PORT else None)
        self.record['parentPin'] = '0' * 64
        self.seal()
        with self.assertRaises(RuntimeError):
            release.Patch(self.label, self.pin, 'candidate')
        self.record['parentPin'] = release.PARENT_PIN
        self.record['initial']['qqbot'] = str(d.OLD_QQ)
        self.seal()
        with self.assertRaises(RuntimeError):
            release.Patch(self.label, self.pin, 'qqbot')
        (self.tools/'changed').touch()
        with self.assertRaises(RuntimeError):
            release.Patch(self.label, self.pin, 'production')

    def test_no_migration_or_h5_repoint_and_correct_rollback_for_current_schema(self):
        current = release.Patch(self.label, self.pin, 'production')
        pointer = self.root / 'app'
        pointer.symlink_to(current.initial)
        self.replace(d, 'APP', pointer)
        self.replace(d, 'pid', Mock(return_value=1234))
        self.replace(d, 'stopped', Mock(return_value=True))
        self.replace(d, 'query', Mock(return_value='t'))
        def point(path, previous, desired):
            self.assertEqual(path, pointer)
            self.assertEqual(path.readlink(), previous)
            path.unlink()
            path.symlink_to(desired)
        self.replace(d, 'point', point)
        current.check_bindings = Mock()
        current.material = Mock()
        current.start = Mock(return_value=1)
        current.verify = Mock()
        (current.state/'started.json').write_text(json.dumps({'pin':self.pin, 'target':'production'}))
        with patch.object(d, 'atomic', side_effect=lambda path, raw: path.write_bytes(raw)):
            current.forward()
            self.assertEqual(pointer.readlink(), current.backend)
            current.restore()
        self.assertEqual(pointer.readlink(), current.initial)
        d.migrate.assert_not_called()
        current.verify.assert_called_with(False)

    def test_rollback_rejects_unrelated_unit_dropin(self):
        current = release.Patch(self.label, self.pin, 'candidate')
        current.check_bindings = Mock()
        current.record['overrides'] = {u:['old','new'] for u in current.units}
        self.replace(d, 'dropin', lambda u: self.root / u)
        for unit, value in zip(current.units, ('new','third-party')):
            d.dropin(unit).write_text(value)
        (current.state/'started.json').write_text(json.dumps({'pin':self.pin, 'target':'candidate'}))
        with self.assertRaises(RuntimeError):
            current.check_recoverable()
        self.assertEqual(d.dropin(current.units[0]).read_text(), 'new')

    def test_remaining_group_override_cannot_deploy_or_target_web(self):
        with self.assertRaises(RuntimeError):
            release.RemainingGroup(self.label, self.pin, 'qqbot').run('apply')
        with self.assertRaises(RuntimeError):
            release.RemainingGroup(self.label, self.pin, 'production').run('rollback')

    def test_stage_rejects_drift_before_writing(self):
        source = self.root / 'input'
        source.mkdir()
        (source / 'service.py').write_text('actual')
        dest = self.root / 'forbidden'
        with self.assertRaises(RuntimeError):
            release.stage_tree(source, dest, {'service.py':'b' * 64})
        self.assertFalse(dest.exists())


if __name__ == '__main__':
    unittest.main()
