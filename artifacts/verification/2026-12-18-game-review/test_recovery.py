"""Cloud-only fault injection with an in-memory service manager. Never contacts systemd."""
import unittest
from unittest.mock import patch

import activate_web as previous


class RecoveryTests(unittest.TestCase):
    def test_stopped_units_are_eligible_for_recovery_but_not_a_forward_change(self):
        # Reproduce the old dependency on an active PID independently of application files.
        with patch('release_common.show', return_value='0'):
            with self.assertRaises(RuntimeError):
                previous.pid('offline-api')
        from review_guard import service_present
        for state in ('failed', 'inactive'):
            for name in ('chickenbro-api', 'chickenbro-test-worker'):
                values = {'MainPID': '0', 'ControlPID': '0', 'ActiveState': state}
                with self.subTest(unit=name, state=state), patch('review_guard.show', side_effect=lambda u,k:values[k]):
                    self.assertFalse(service_present(name, recovering=True))
                    with self.assertRaises(RuntimeError):
                        service_present(name, recovering=False)
                    values['MainPID'] = '77'
                    with self.assertRaises(RuntimeError):
                        service_present(name, recovering=True)

    def test_recovery_reads_the_pinned_identity_even_if_new_package_is_unreadable(self):
        from activate_review import release_identity
        from pathlib import Path
        import hashlib
        data = b'{"tag":"v4","backend":"damaged"}'
        with patch.object(Path, 'read_bytes', return_value=data), patch('activate_review.manifest', side_effect=RuntimeError):
            pin = hashlib.sha256(data).hexdigest()
            self.assertEqual(release_identity('v4', pin, True)['backend'], 'damaged')
            with self.assertRaises(RuntimeError):
                release_identity('v4', pin, False)
            for name in ('v5', '../v4'):
                with self.assertRaises(RuntimeError):
                    release_identity(name, pin, True)
            with self.assertRaises(RuntimeError):
                release_identity('v4', '0'*64, True)

    def test_retry_wait_cannot_be_a_fence_until_explicitly_stopped(self):
        import review_guard as guard
        values = {'MainPID':'0', 'ControlPID':'0', 'ActiveState':'activating', 'SubState':'auto-restart'}
        def cancel(command, unit):
            self.assertEqual(command, 'stop')
            values['ActiveState'] = 'inactive'
        pairs = {'test': ('api', 'worker')}
        with patch.object(guard, 'show', side_effect=lambda u,k:values[k]), patch.object(guard, 'drain'):
            with self.assertRaises(RuntimeError):
                guard.service_present('api', recovering=False)
            with self.assertRaises(RuntimeError):
                guard.stopped(pairs, lambda _:True)
            with patch.object(guard, 'service') as service:
                with self.assertRaises(RuntimeError):
                    guard.pause(pairs, lambda _:True)
                self.assertEqual(service.call_args_list[0].args, ('stop', 'api'))
            with patch.object(guard, 'service', side_effect=cancel) as service:
                guard.pause(pairs, lambda _:True)
                self.assertEqual(service.call_count, 2)
                self.assertTrue(guard.stopped(pairs, lambda _:True))

    def test_restart_if_final_queue_check_fails_before_first_write(self):
        from review_guard import transition
        for error in (False, RuntimeError('psql failed')):
            def check():
                if error:
                    raise error
                return False
            trace = []
            with self.assertRaises(RuntimeError):
                transition(lambda: lambda:trace.append('restart'), check,
                           lambda:trace.append('apply'), lambda:trace.append('restore'))
            self.assertEqual(trace, ['restart'])

    def test_recovery_checks_only_the_requested_parent_target(self):
        import activate_review as activate
        live = {'backend':'old', 'production':'web', 'candidate':'missing',
                'productionFiles':{'index.html':'ok'}, 'candidateFiles':{}}
        new = {'parentManifest':activate.PARENT, 'base':'old', 'executors':{},
               'bindings':{'production':{'unit':'verified'},'candidate':{'unit':'drift'}}}
        with patch.object(activate, 'manifest', return_value=live), \
             patch.object(activate, 'release_identity', return_value=new), \
             patch.object(activate, 'inventory', side_effect=lambda p:live['productionFiles'] if str(p)=='web' else None) as scan, \
             patch.object(activate.web, 'check_packages', side_effect=AssertionError('requires an older base')), \
             patch.object(activate, 'bindings', return_value={'unit':'verified'}) as identity:
            self.assertEqual(activate.check_inputs('v4','test','production'), (live,new))
            self.assertEqual(scan.call_count, 1)
            identity.assert_called_once_with('production')
            with self.assertRaises(RuntimeError):
                activate.check_inputs('v4','test','candidate')
            scan.side_effect = lambda p: {}
            with self.assertRaises(RuntimeError):
                activate.check_inputs('v4','test','production')

    def test_environment_fingerprint_covers_optionality_order_and_material_only_in_private_record(self):
        import stage_review as stage
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'test.env'
            first = str(path) + ' (ignore_errors=no)'
            second = str(path) + '.missing (ignore_errors=yes)'
            with patch.object(stage, 'show', return_value=first+'\n'+second):
                with self.assertRaises(RuntimeError):
                    stage.environment('test')
                path.write_text('DUMMY=one')
                initial = stage.environment('test')
                self.assertNotIn('DUMMY', str(initial))
                path.write_text('DUMMY=two')
                self.assertNotEqual(initial, stage.environment('test'))
                path.write_text('DUMMY=one')
            with patch.object(stage, 'show', return_value=second+'\n'+first):
                self.assertNotEqual(initial, stage.environment('test'))

    def test_resume_never_uses_changed_environment(self):
        import review_guard as guard
        def changed():
            raise RuntimeError('environment drift')
        with patch.object(guard, 'unit_state', return_value='active'), patch.object(guard, 'drain'), \
                patch.object(guard, 'service') as service, patch.object(guard,'stopped',return_value=False):
            with self.assertRaisesRegex(RuntimeError, 'environment drift'):
                guard.pause({'test': ('api', 'worker')}, lambda _: True, before_start=changed)
            self.assertTrue(all(call.args[0] == 'stop' for call in service.call_args_list))

    def test_partial_or_changing_unit_is_never_treated_as_stopped(self):
        from review_guard import service_present
        for state, pid, control in [('deactivating',0,0),('active',0,0),('failed',0,42),('activating',12,0)]:
            values = {'ActiveState': state, 'MainPID': str(pid), 'ControlPID': str(control)}
            with self.subTest(state=state), patch('review_guard.show', side_effect=lambda u,k:values[k]):
                with self.assertRaises(RuntimeError):
                    service_present('worker', recovering=True)

    def test_failure_after_start_restores_old_version_even_if_failed_unit_stop_reports_error(self):
        from review_guard import transition
        trace, stopped = [], [False]
        def stop():
            trace.append('stop')
            stopped[0] = True
            if trace.count('stop') == 2:
                raise RuntimeError('already failed')
        def apply():
            trace.append('apply')
            stopped[0] = False
            raise RuntimeError('failed new API')
        with self.assertRaisesRegex(RuntimeError, 'failed new API'):
            transition(stop, lambda: stopped[0], apply, lambda:trace.append('restore'))
        self.assertEqual(trace, ['stop','apply','stop','restore'])

    def test_no_pointer_change_if_worker_cannot_be_fenced_or_queue_gains_work(self):
        from review_guard import transition
        for safe in ([False], [True,False]):
            trace = []
            states = iter(safe)
            def apply():
                trace.append('attempt')
                raise RuntimeError('startup failure')
            with self.assertRaises(RuntimeError):
                transition(lambda:None, lambda:next(states), apply, lambda:trace.append('restore'))
            self.assertNotIn('restore', trace)
            self.assertEqual(trace, [] if len(safe) == 1 else ['attempt'])


if __name__ == '__main__':
    unittest.main()
