"""Fault tests for this release, without contacting a service or database."""
import hashlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import accept_release as acceptance
import deploy
import recover_databases as recovery


class Safety(unittest.TestCase):
    label = 'arch-20261221-0123456789abcdef'

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        root = patch.object(deploy, 'ROOT', self.root)
        root.start()
        self.addCleanup(root.stop)
        parent = self.root / self.label
        parent.mkdir()
        data = json.dumps({'label': self.label, 'tools': deploy.inventory(deploy.TOOLS),
            'initial': {t: str(deploy.old(t)) for t in deploy.UNITS}}).encode()
        (parent/'pinned.json').write_bytes(data)
        self.pin = hashlib.sha256(data).hexdigest()

    def test_deployment_pin_and_scope(self):
        for target in ('production','qqbot'):
            with self.assertRaises(RuntimeError):
                deploy.Release(self.label, self.pin, target, 'drill')
        with self.assertRaises(RuntimeError):
            deploy.Release(self.label, '0'*64, 'candidate')
        with self.assertRaises(RuntimeError):
            deploy.Release('../' + self.label, self.pin, 'production')
        with patch.object(deploy, 'inventory', return_value={'file': 'drift'}), self.assertRaises(RuntimeError):
            deploy.Release(self.label, self.pin, 'candidate')

    def test_candidate_cannot_replay_an_old_drill(self):
        c = deploy.Release(self.label, self.pin, 'candidate')
        d = deploy.Release(self.label, self.pin, 'candidate', 'drill')
        self.assertNotEqual(c.state, d.state)
        (c.state/'started.json').touch()
        with self.assertRaises(RuntimeError):
            deploy.Release(self.label, self.pin, 'candidate', 'drill')

    def test_qq_cannot_be_a_migration_target(self):
        with patch.object(recovery, 'postgres') as execute:
            for db, socket in [('qqbot','/var/run/postgresql'), ('candidate','/tmp')]:
                with self.assertRaises(RuntimeError):
                    recovery.migrate(db, self.root, socket=socket)
            execute.assert_not_called()

    def test_active_import_or_delivery_blocks_switch(self):
        with patch.object(deploy, 'empty', return_value=True), patch.object(deploy, 'query') as query:
            query.side_effect = ['f', '1']
            self.assertFalse(deploy.idle(deploy.DB['production']))
            self.assertIn("status='reserved' AND lease_expires_at>now()", query.call_args.args[1])
            query.side_effect = ['2']
            self.assertFalse(deploy.idle(deploy.DB['qqbot']))
            self.assertIn('qq_channel.outbox', query.call_args.args[1])
            query.side_effect = ['t']
            self.assertTrue(deploy.idle(deploy.DB['candidate']))

    def test_no_switch_after_changed_pid_or_expired_preflight(self):
        c = deploy.Release(self.label, self.pin, 'candidate')
        c.material = c.check_paths = c.verify = Mock()
        with patch.object(deploy, 'pid', return_value=7), patch.object(deploy, 'pause') as stop:
            for delta, pids in [(901,[7,7]), (-60,[7,7]), (1,[6,7])]:
                (c.state/'preflight.json').write_text(json.dumps(
                    {'pin': self.pin, 'pids': pids, 'time': time.time()-delta}))
                with self.assertRaisesRegex(RuntimeError, 'stale'):
                    c.run('apply')
            stop.assert_not_called()

    def test_inflight_or_missing_preflight_does_not_mutate(self):
        c = deploy.Release(self.label, self.pin, 'production')
        c.material = c.check_paths = c.verify = Mock()
        with patch.object(deploy, 'idle', return_value=False), patch.object(deploy, 'pause') as stop:
            with self.assertRaisesRegex(RuntimeError, 'active work'):
                c.run('preflight')
            with self.assertRaises(FileNotFoundError):
                c.run('apply')
            stop.assert_not_called()

    def test_drift_prevents_start(self):
        c = deploy.Release(self.label, self.pin, 'candidate')
        path = self.root/'override.conf'
        path.write_bytes(b'old')
        c.check_bindings = Mock()
        c.overrides = Mock(return_value={path:b'new'})
        with patch.object(deploy, 'service') as service, self.assertRaises(RuntimeError):
            try:
                c.start(True)
            finally:
                service.assert_not_called()

    def started(self, release):
        (release.state/'started.json').write_text(json.dumps({'pin':self.pin, 'target':release.target}))

    def test_recover_a_half_switched_backend_without_reverting_data(self):
        c = deploy.Release(self.label, self.pin, 'production')
        self.started(c)
        c.material = c.check_bindings = c.verify = Mock()
        c.start = Mock()
        app = self.root / 'app'
        html = self.root / 'web'
        c.backend = self.root / 'next'
        c.backend.mkdir()
        c.paths['compat'] = self.root / 'compat'
        c.paths['compat'].mkdir()
        app.symlink_to(c.backend)
        html.symlink_to(deploy.OLD_STATIC['production'])
        with patch.object(deploy, 'APP', app), patch.dict(deploy.STATIC, {'production':html}), \
                patch.object(deploy, 'query', return_value='t'), patch.object(deploy, 'pid', return_value=5), \
                patch.object(deploy, 'stopped', return_value=True), patch.object(deploy, 'pause'):
            c.run('rollback')
            self.assertEqual(app.resolve(), c.paths['compat'])
            self.assertEqual(html.resolve(), deploy.OLD_STATIC['production'])
            c.start.assert_called_once_with(False)
            self.assertTrue((c.state/'recovered.json').exists())

    def test_one_changed_override_is_recoverable_but_a_third_value_is_not(self):
        c = deploy.Release(self.label, self.pin, 'candidate')
        self.started(c)
        c.material = c.check_bindings = Mock()
        c.record['overrides'] = {u:[str(c.initial),str(c.backend)] for u in c.units}
        drop = lambda unit: self.root / unit
        for index,u in enumerate(c.units):
            drop(u).write_bytes(c.override_for(u,c.backend if index else c.initial))
        html = self.root/'web'
        html.symlink_to(deploy.OLD_STATIC['candidate'])
        with patch.object(deploy, 'dropin', drop), patch.dict(deploy.STATIC, {'candidate':html}):
            c.check_recoverable()
            drop(c.units[0]).write_text('unrelated')
            with self.assertRaises(RuntimeError):
                c.check_recoverable()
            self.assertEqual(drop(c.units[1]).read_text(), str(c.backend))

    def test_recovery_requires_this_pin_before_stop(self):
        c = deploy.Release(self.label, self.pin, 'production')
        c.material = c.check_bindings = c.check_paths = Mock()
        (c.state/'started.json').write_text(json.dumps({'target':c.target,'pin':'x'*64}))
        with patch.object(deploy, 'pause') as stop, self.assertRaises(RuntimeError):
            try:
                c.run('rollback')
            finally:
                stop.assert_not_called()

    def test_rollback_never_overwrites_unrelated_change(self):
        c = deploy.Release(self.label, self.pin, 'candidate')
        path = self.root/'override.conf'
        path.write_bytes(b'unrelated')
        self.started(c)
        c.material = c.check_bindings = Mock()
        c.record['overrides'] = {u:['old','new'] for u in c.units}
        c.overrides = lambda new: {path: b'new' if new else b'old'}
        with patch.object(deploy, 'dropin', return_value=path), patch.object(deploy, 'stopped',return_value=True), self.assertRaises(RuntimeError):
            c.restore()
        self.assertEqual(path.read_bytes(), b'unrelated')

    def test_probe_rejects_stale_or_incomplete_worker(self):
        with patch.object(acceptance, 'LoopbackTLS') as tls:
            response = tls.return_value.getresponse.return_value
            response.status = 200
            response.getheader.return_value = 'no-store'
            for stale in (True,False):
                response.read.return_value = json.dumps({'status':'ready','stale':stale,
                    'sampledAt':acceptance.now().isoformat(),'components':{'worker':{'status':'ready'}}})
                with self.assertRaises(RuntimeError):
                    acceptance.sample('production')

    def test_broken_backend_does_not_block_rollback_material(self):
        c = deploy.Release(self.label, self.pin, 'production')
        c.check_bindings = Mock()
        c.record['delivery'] = {'compat': {'base': 'valid'}}
        with patch.object(deploy, 'check_old') as previous, patch.object(
                deploy, 'digest', return_value=deploy.CLI_HASH), patch.object(
                deploy, 'inventory', return_value={'base': 'valid'}) as scan:
            c.material(True)
            previous.assert_called_once_with('production')
            scan.assert_called_once_with(c.paths['compat'])


if __name__ == '__main__':
    unittest.main()
