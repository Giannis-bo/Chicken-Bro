import unittest
from uuid import uuid4


class Poe2ApplicationContractTests(unittest.TestCase):
    def test_legacy_display_drops_only_the_phantom_zero_without_mutating_the_archive(self):
        from datetime import datetime, timezone
        from server.app.poe2.application import build_packet
        from server.app.poe2.domain import Poe2Build
        from server.app.poe2.engine import LEGACY_VERSION, RELEASE_VERSION
        summary = {'weaponSetPoints': [2, 1, 0]}
        for version, expected in ((LEGACY_VERSION, [2, 1]), (RELEASE_VERSION, [2, 1, 0])):
            build = Poe2Build(uuid4(), uuid4(), 'sample', '', '', '', 'a'*64, version, '', summary,
                              datetime.now(timezone.utc))
            self.assertEqual(build_packet(build)['summary']['weaponSetPoints'], expected)
        self.assertEqual(summary['weaponSetPoints'], [2, 1, 0])

    def test_archived_build_can_be_read_but_a_missing_engine_cannot_charge_or_enqueue(self):
        import os
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from server.app.poe2.engine import LEGACY_VERSION, RELEASE_VERSION, PobEngine
        from server.app.poe2.application import Poe2Application, Poe2Error
        owner = SimpleNamespace(user_id=uuid4())
        for stored, error in [('unregistered', 'POE2_ENGINE_VERSION_MISMATCH'),
                              (LEGACY_VERSION, 'POE2_LEGACY_ENGINE_UNAVAILABLE')]:
            with self.subTest(stored=stored), patch.dict(os.environ, {
                    'POE2_ENGINE_VERSION': RELEASE_VERSION, 'POE2_LEGACY_RUNTIME_ROOT': '/missing/archive'}):
                repo, admit = Mock(), Mock()
                build = SimpleNamespace(id=uuid4(), input_sha256='a' * 64, engine_version=stored,
                                        source_xml='<PathOfBuilding2><Build/><Tree><Spec treeVersion="0_5"/></Tree></PathOfBuilding2>')
                repo.get_build.return_value = build
                app = Poe2Application(repo, PobEngine())
                self.assertIs(app.read_build(owner, build.id), build)
                if stored == 'unregistered':
                    self.assertIsNone(app.baseline_job(owner, build.id))
                    repo.reusable_job.assert_not_called()
                for reuse in (True, False):
                    with self.assertRaisesRegex(Poe2Error, error):
                        app.submit_job(owner, build.id, {'level': 91}, 'key', reuse=reuse, admit=admit)
                repo.create_job.assert_not_called()
                admit.assert_not_called()

    def test_unregistered_result_does_not_create_a_build(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from server.app.poe2.application import Poe2Application, Poe2Error
        repo, engine = Mock(), Mock()
        engine.calculate.return_value = {'stats': {'Life': 100}, 'exportCode': 'x', 'inputSha256': 'a'*64,
                                         'engineVersion': 'typo', 'summary': {'treeVersion': '1_0'}}
        with self.assertRaisesRegex(Poe2Error, 'POE2_ENGINE_VERSION_MISMATCH'):
            Poe2Application(repo,engine).import_build(SimpleNamespace(user_id=uuid4()),
                '<PathOfBuilding2><Build/><Tree><Spec treeVersion="1_0"/></Tree></PathOfBuilding2>')
        repo.create_build.assert_not_called()

    def test_compare_rejects_different_baselines_and_engine_versions(self):
        from server.app.poe2.application import compare_results, Poe2Error
        a = {'buildId': 'a', 'status': 'succeeded', 'result': {
            'inputSha256': 'x', 'engineVersion': '1', 'stats': {'Life': 100, 'CombinedDPS': 200}}}
        for b in ({**a, 'buildId': 'b'}, {**a, 'result': {**a['result'], 'engineVersion': '2'}},
                  {**a, 'status': 'queued'}):
            with self.assertRaises(Poe2Error):
                compare_results([a, b])

    def test_compare_has_explicit_zero_baseline_and_real_delta(self):
        from server.app.poe2.application import compare_results
        a = {'buildId': 'a', 'status': 'succeeded', 'result': {
            'inputSha256': 'x', 'engineVersion': '1', 'stats': {'Life': 100, 'CombinedDPS': 0}}}
        b = {**a, 'result': {**a['result'], 'stats': {'Life': 120, 'CombinedDPS': 10}}}
        result = compare_results([a, b])
        self.assertEqual(result['metrics']['Life'], {'baseline': 100, 'candidate': 120, 'delta': 20, 'percent': 20.0})
        self.assertIsNone(result['metrics']['CombinedDPS']['percent'])

    def test_success_requires_identity_and_finite_domain_metrics(self):
        from server.app.poe2.application import validate_result, Poe2Error
        for result in ({}, {'stats': {'Life': float('nan')}}, {'stats': {'Life': 0}},
                       {'stats': {'Life': 10}, 'engineVersion': 'unverified'}):
            with self.assertRaises(Poe2Error):
                validate_result(result)


if __name__ == '__main__':
    unittest.main()
