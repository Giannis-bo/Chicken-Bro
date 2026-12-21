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
        # Never allow any test to reach a serving database.
        sql = patch.object(deploy,'query',return_value='0')
        sql.start()
        self.addCleanup(sql.stop)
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

    def test_retry_is_independent_and_requires_verified_recovery_of_previous_attempt(self):
        p = deploy.Release(self.label, self.pin, 'production')
        self.started(p)
        c = deploy.Release(self.label, self.pin, 'candidate')
        self.started(c)
        (c.state/'activated.json').write_text('retained')
        with self.assertRaises(RuntimeError):
            deploy.Release(self.label, self.pin, 'production', 'retry1')
        for previous in ('/invalid', str(p.paths['compat'])):
            (p.state/'recovered.json').write_text(json.dumps(
                {'pin':self.pin, 'target':'production', 'backend':previous}))
            if previous == '/invalid':
                with self.assertRaises(RuntimeError):
                    deploy.Release(self.label, self.pin, 'production', 'retry1')
        retry = deploy.Release(self.label, self.pin, 'production', 'retry1')
        self.assertNotEqual(retry.state, p.state)
        self.assertEqual(retry.previous, p.paths['compat'])
        self.assertFalse((retry.state/'started.json').exists())
        self.assertEqual((c.state/'activated.json').read_text(), 'retained')
        with self.assertRaises(RuntimeError):
            deploy.Release(self.label, self.pin, 'production', 'retry2')
        with self.assertRaises(RuntimeError):
            deploy.Release(self.label, self.pin, 'production', 'retry0')

    def test_new_delivery_binds_previous_compat_separately_and_leaves_active_candidate(self):
        old = {'web':{'app':'old'}, 'candidate':{'js':'old'}, 'compat':{'app':'bridge1'}}
        new = {'web':{'app':'new'}, 'candidate':{'js':'new'}, 'compat':{'app':'bridge2'}}
        parent = {'label':self.label, 'delivery':old}
        paths = deploy.destinations(self.label)
        active = {'production':paths['compat'], 'candidate':paths['web'], 'qqbot':deploy.old('qqbot')}
        files = {paths['compat']:old['compat'],paths['web']:old['web'],paths['candidate']:old['candidate']}
        lookup = {units[0]:active[t] for t,units in deploy.UNITS.items()}
        with patch.object(deploy,'check_old'), patch.object(deploy,'check_pair') as pair, \
                patch.object(deploy,'process',side_effect=lambda u:(lookup[u],{})), \
                patch.object(deploy,'inventory',side_effect=lambda p:files[p]), \
                patch.object(deploy,'config',return_value={'cfg':True}), \
                patch.object(deploy,'show',return_value='inactive'), patch.object(deploy,'idle',return_value=True):
            initial, bound = deploy.probe(new, parent, 'production')
            self.assertEqual(initial, {'production':str(paths['compat'])})
            self.assertEqual(bound, {'production':old['compat']})
            self.assertIn(('candidate',paths['web'],paths['candidate']), [call.args for call in pair.call_args_list])
            with self.assertRaises(RuntimeError):
                deploy.probe(new, None, 'production')
            # A retained Candidate on A must not obstruct a second production
            # repair on C after B introduced a different rollback bridge.
            mid = {'label':self.label+'-b', 'parentLabel':self.label,
                   'parentPin':'b'*64, 'delivery': {**new, 'compat':{'app':'bridge-mid'}}}
            bridge = deploy.destinations(mid['label'])['compat']
            files[bridge] = mid['delivery']['compat']
            lookup[deploy.UNITS['production'][0]] = bridge
            with patch.object(deploy,'pinned',return_value=parent) as read:
                previous, bindings = deploy.probe(new, mid, 'production')
                read.assert_called_once_with(self.root/self.label/'pinned.json', 'b'*64)
                self.assertEqual(previous['production'],str(bridge))
                self.assertEqual(bindings['production'], files[bridge])
            lookup[deploy.UNITS['production'][0]] = paths['compat']
            files[paths['candidate']] = {'js':'unexpected'}
            with self.assertRaises(RuntimeError):
                deploy.probe(new, parent, 'production')

    def test_recovery_accepts_known_pending_jobs_only_after_leases_end(self):
        with patch.object(deploy,'query') as query:
            query.side_effect = ['t','1','t','0']
            self.assertFalse(deploy.handoff_safe(deploy.DB['candidate']))
            self.assertTrue(deploy.handoff_safe(deploy.DB['candidate']))
            sql = query.call_args.args[1]
            for term in ("run_simulation", "chat.executions", "character_imports",
                         "build_import_requests", "lease_expires_at", "clock_timestamp()"):
                self.assertIn(term, sql)
            query.side_effect = ['0']
            self.assertTrue(deploy.handoff_safe(deploy.DB['qqbot']))
            self.assertIn('official_queries', query.call_args.args[1])
            self.assertNotIn('build_import_requests', query.call_args.args[1])

    def test_two_offline_workers_do_not_block_independent_recovery(self):
        def status(unit, field):
            offline = unit in {deploy.UNITS[t][1] for t in deploy.PORT}
            return {'ActiveState':'failed' if offline else 'active', 'MainPID':'0' if offline else '11',
                    'ControlPID':'0'}[field]
        for target in deploy.PORT:
            c = deploy.Release(self.label,self.pin,target)
            c.material = c.check_recoverable = Mock()
            c.recover = Mock()
            with patch.object(deploy, 'pid', side_effect=RuntimeError('offline')), \
                    patch.object(deploy,'show',side_effect=status) as read:
                c.run('rollback')
                c.recover.assert_called_once_with()
                self.assertEqual({call.args[0] for call in read.call_args_list},
                                 {u for t in deploy.UNITS if t != target for u in deploy.UNITS[t]})
                calls = 0
                def changed(unit, field):
                    nonlocal calls
                    if field == 'MainPID' and unit == deploy.UNITS['qqbot'][0]:
                        calls += 1
                        return str(12+calls)
                    return status(unit,field)
                read.side_effect = changed
                with self.assertRaisesRegex(RuntimeError, 'unrelated service changed'):
                    c.run('rollback')

    def test_auto_recovery_stops_ingress_then_consumer_with_nonempty_queue(self):
        c = deploy.Release(self.label, self.pin, 'production')
        c.material = c.verify = c.check_recoverable = c.check_bindings = Mock()
        c.forward = Mock(side_effect=RuntimeError('consumer crashed'))
        c.restore = Mock()
        with patch.object(deploy,'pid',return_value=8), patch.object(deploy,'service') as service, \
                patch.object(deploy,'stopped',return_value=True), patch.object(deploy,'idle',return_value=True) as idle, \
                patch.object(deploy,'pause',return_value=None), patch.object(deploy,'drain',create=True) as drain:
            c.run('preflight')
            idle.return_value = False
            with self.assertRaisesRegex(RuntimeError, 'consumer crashed'):
                c.run('apply')
            self.assertEqual([call.args for call in service.call_args_list],
                             [('stop',c.units[0]), ('stop',c.units[1])])
            self.assertEqual(drain.call_args.args[:2], (c.db, deploy.handoff_safe))
            c.restore.assert_called_once_with()

    def official_race(self, arrivals):
        c = deploy.Release(self.label, self.pin, 'qqbot')
        c.check_recoverable = c.material = c.check_paths = c.check_bindings = Mock()
        c.verify = Mock()
        events = []
        c.forward = Mock(side_effect=lambda: events.append('switch'))

        def service(operation, *units):
            self.assertTrue(set(units) <= set(c.units))
            events.append((operation, *units))

        with patch.object(deploy, 'pid', return_value=7), patch.object(deploy,'service',side_effect=service), \
                patch.object(deploy, 'pause', side_effect=AssertionError('Web-only drain')), \
                patch.object(deploy, 'check_channel'), patch.object(deploy, 'ready_official'), \
                patch.object(deploy, 'stopped', return_value=True), \
                patch.object(deploy, 'idle', side_effect=[True, *arrivals]), \
                patch.object(deploy, 'drain', side_effect=lambda *a, **k: events.append('drain')):
            c.run('preflight')
            if any(arrivals):
                c.run('apply')
            else:
                with self.assertRaisesRegex(RuntimeError, 'busy'):
                    c.run('apply')
                c.forward.assert_not_called()
        return events

    def test_official_gateway_drains_late_message_while_running(self):
        gateway, monitor = deploy.UNITS['qqbot']
        self.assertEqual(self.official_race([False, True]), [
            'drain', ('stop', gateway), ('start', gateway, monitor),
            'drain', ('stop', gateway), ('stop', monitor), 'switch'])

    def test_official_continuous_arrivals_leave_the_original_gateway_running(self):
        gateway, monitor = deploy.UNITS['qqbot']
        self.assertEqual(self.official_race([False]*3),
                         ['drain', ('stop', gateway), ('start', gateway, monitor)]*3)

    def test_revocation_recovery_has_no_forward_or_web_path(self):
        with patch.object(deploy.Release,'run') as run:
            for target, action in (('candidate','rollback'), ('production','previous'),
                                   ('qqbot','apply'), ('qqbot','preflight'), ('qqbot','verify')):
                with self.assertRaises(RuntimeError):
                    deploy.RemainingGroupRecovery(self.label,self.pin,target).run(action)
            run.assert_not_called()
            for action in ('check-recovery','rollback','previous'):
                deploy.RemainingGroupRecovery(self.label,self.pin,'qqbot').run(action)
                run.assert_called_with(action)

    def test_only_one_disabled_group_and_one_matching_survivor_allow_recovery(self):
        channel = self.root / 'bindings'
        channel.write_text(json.dumps({'approvedGroupBindings':{'1127827451':'g1','699343722':'g2'},
                                       'enabled':True,'allowedGroupOpenIds':['g1','g2']}))
        c = deploy.RemainingGroupRecovery(self.label,self.pin,'qqbot')
        with patch.object(deploy, 'CHANNEL', channel), patch.object(deploy, 'CHANNEL_SHA',deploy.digest(channel)), \
                patch.object(deploy,'query') as query:
            query.return_value = json.dumps(['g1','g2'])
            c.validate_channel()
            self.assertIn('official_group_revocations',query.call_args.args[1])
            for invalid in (None,[],['g1','g1'],['g1','unknown'],['g1',None]):
                query.return_value = json.dumps(invalid)
                with self.assertRaises(RuntimeError):
                    c.validate_channel()
            query.return_value = json.dumps(['g2','g1'])
            channel.write_text('{}')
            with self.assertRaises(RuntimeError):
                c.validate_channel()

    def test_remaining_group_rechecks_policy_and_revocation_after_gateway_ready(self):
        c = deploy.RemainingGroupRecovery(self.label, self.pin, 'qqbot')
        health = self.root / 'gateway.json'
        data = {'gatewayReady':True,'observedAt':time.time(),'runtimeRevision':deploy.REVISION,
                'allowedGroupCount':2,'queryOnly':True,'guidanceModelEnabled':True,'guidanceToolAccess':False}
        c.validate_channel = Mock()
        with patch.object(deploy,'QQ_HEALTH',health):
            health.write_text(json.dumps(data))
            c.wait_channel(time.time()-5)
            self.assertEqual(c.validate_channel.call_count, 2)
            c.validate_channel.side_effect = [None, RuntimeError('revoked during restart')]
            with self.assertRaisesRegex(RuntimeError,'revoked during restart'):
                c.wait_channel(time.time()-5)
            c.validate_channel.side_effect = None
            health.write_text(json.dumps({**data,'guidanceToolAccess':True}))
            with self.assertRaisesRegex(RuntimeError,'policy mismatch'):
                c.wait_channel(time.time()-5)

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
        c.material = c.check_bindings = Mock()
        c.verify = Mock()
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
                patch.object(deploy, 'stopped', return_value=True), patch.object(deploy, 'service'), \
                patch.object(deploy, 'drain', create=True), patch.object(deploy, 'pause'), \
                patch.object(deploy, 'show', return_value='0'):
            c.run('check-recovery')
            c.verify.assert_not_called()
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

    def test_official_heartbeat_requires_fresh_counts_ages_and_no_overdue_lane(self):
        path = self.root/'monitor'
        valid = {'schemaVersion':'chickenbro-worker-heartbeat-v2',
                 'lanes':{k:{'pending':0,'oldestSeconds':0,'overdue':0}
                          for k in ('qq_inbox','qq_outbox','qq_queries')}}
        path.write_text(json.dumps(valid))
        path.chmod(0o600)
        deploy.official_backlog(path)
        for invalid in ({}, {'pending':1,'oldestSeconds':300,'overdue':0},
                        {'pending':1,'oldestSeconds':281,'overdue':1},
                        {'pending':0,'oldestSeconds':-1,'overdue':0}):
            with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                path.write_text(json.dumps({**valid, 'lanes':{**valid['lanes'],'qq_inbox':invalid}}))
                deploy.official_backlog(path)
        path.write_text(json.dumps(valid))
        with self.assertRaises(RuntimeError):
            deploy.official_backlog(path, since=time.time()+2)

    def test_preflight_reports_stranded_simulations_without_implicitly_repairing(self):
        c = deploy.Release(self.label, self.pin, 'production')
        c.verify = c.material = Mock()
        with patch.object(deploy,'query', return_value='1'), patch.object(deploy,'idle', return_value=True), \
                patch.object(deploy,'pid',return_value=11), patch.object(recovery,'postgres') as execute:
            with self.assertRaisesRegex(RuntimeError, 'reconcile'):
                c.run('preflight')
            execute.assert_not_called()
            self.assertFalse((c.state/'preflight.json').exists())
        with patch.object(recovery,'postgres') as execute, self.assertRaises(RuntimeError):
            try:
                recovery.reconcile('qqbot',self.root)
            finally:
                execute.assert_not_called()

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
