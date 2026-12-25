"""Cloud-only real engine acceptance against independently exported upstream fixtures."""
import json
import os
from pathlib import Path
import unittest


@unittest.skipUnless(os.environ.get('POE2_FIXTURE_DIR'), 'cloud engine fixture directory required')
class CloudPobTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('POE2_LEGACY_FIXTURE_DIR'), 'dual release fixtures required')
    def test_release_and_archive_in_one_process_with_third_weapon_set(self):
        from xml.etree import ElementTree as ET
        from server.app.poe2.engine import LEGACY_VERSION, RELEASE_VERSION, PobEngine, pinned_engine
        engine = PobEngine()
        legacy = Path(os.environ['POE2_LEGACY_FIXTURE_DIR']) / 'build-1.xml'
        old = engine.calculate(legacy.read_text())
        self.assertEqual(old['engineVersion'], LEGACY_VERSION)
        self.assertEqual(old['summary']['treeVersion'], '0_5')
        self.assertEqual(old['summary']['weaponSetPoints'], [0, 0])
        fixtures = Path(os.environ['POE2_FIXTURE_DIR'])
        xml = ET.fromstring((fixtures / 'build-1.xml').read_text())
        node = json.loads((fixtures / 'build-1.json').read_text())['reachableNode']
        spec = xml.find('Tree/Spec')
        spec.set('nodes', ','.join(filter(None, [spec.get('nodes'), str(node)])))
        ET.SubElement(spec, 'WeaponSet3', nodes=str(node))
        result = engine.calculate(ET.tostring(xml, encoding='unicode'))
        self.assertEqual(result['engineVersion'], RELEASE_VERSION)
        self.assertEqual(result['summary']['treeVersion'], '1_0')
        self.assertEqual(result['summary']['weaponSetPoints'], [0, 0, 1])
        self.assertEqual(result['summary']['passivePoints'], 1)
        view = engine.tree(result['exportCode'])
        self.assertEqual(view['weaponSetCount'], 3)
        self.assertEqual(next(n for n in view['nodes'] if n['id'] == node)['allocation'], 3)
        previous = pinned_engine(engine, old['engineVersion']).tree(old['exportCode'])
        self.assertEqual((previous['treeVersion'], previous['weaponSetCount']), ('0_5', 2))
        self.assertEqual(engine.calculate(old['exportCode'])['stats'], old['stats'])

    def test_same_tree_version_preserves_saved_engine_and_rejects_relabeling(self):
        from server.app.poe2.engine import PobEngine, VERSION_026, PREVIOUS_VERSION, RELEASE_VERSION, pinned_engine
        current = PobEngine()
        if current.version != RELEASE_VERSION:
            self.skipTest('requires the current deployment')
        current.require_both()
        for version, fixture in ((PREVIOUS_VERSION, 'fixtures-previous'), (VERSION_026, 'fixtures-026')):
            with self.subTest(version=version):
                previous = pinned_engine(current, version)
                folder = Path(os.environ['POE2_FIXTURE_DIR']).parent / fixture
                source = (folder / 'build-1.xml').read_text()
                expected = json.loads((folder / 'build-1.json').read_text())
                previous.preflight(source, version)
                saved = previous.calculate(source)
                self.assertEqual(saved['engineVersion'], version)
                for key, value in expected['stats'].items():
                    self.assertAlmostEqual(saved['stats'][key], value, places=5)
                self.assertEqual(previous.tree(saved['exportCode'])['engineVersion'], version)
                self.assertEqual(current.calculate(source)['engineVersion'], RELEASE_VERSION)
                changed = previous.calculate(source, {'level': 85})
                self.assertEqual(changed['summary']['level'], 85)
                self.assertEqual(changed['engineVersion'], version)
                previous.version = RELEASE_VERSION
                with self.assertRaisesRegex(RuntimeError, 'POE2_ENGINE_VERSION_MISMATCH'):
                    previous.require_available()

    def test_level_export_and_reimport_bind_the_same_bytes_and_read_old_job_exports(self):
        import base64
        import hashlib
        import zlib
        from server.app.poe2.engine import PobEngine, decode_build
        engine = PobEngine()
        source = (Path(os.environ['POE2_FIXTURE_DIR']) / 'build-1.xml').read_text()
        changed = engine.calculate(source, {'level':85})
        raw = zlib.decompress(base64.urlsafe_b64decode(changed['exportCode']))
        self.assertEqual(hashlib.sha256(raw).hexdigest(), changed['outputSha256'])
        saved_xml = decode_build(changed['exportCode'])
        baseline = engine.calculate(saved_xml)
        self.assertEqual(baseline['summary']['level'], 85)
        self.assertEqual(baseline['stats'], changed['stats'])
        self.assertEqual(baseline['inputSha256'], changed['outputSha256'])
        historical = raw.rstrip() + b'\n'
        previous = base64.urlsafe_b64encode(zlib.compress(historical)).decode()
        self.assertEqual(engine.tree(previous)['inputSha256'], hashlib.sha256(historical).hexdigest())
        self.assertEqual(decode_build(previous), saved_xml)

    def test_engine_child_cannot_create_network_socket(self):
        import subprocess
        import sys
        from server.app.poe2 import engine
        child = subprocess.run([sys.executable, str(Path(engine.__file__).with_name('engine_runner.py')),
            sys.executable, '-c', 'import socket; socket.socket()'], capture_output=True, text=True)
        self.assertNotEqual(child.returncode, 0)
        self.assertIn('Operation not permitted', child.stderr)

    def test_import_roundtrip_and_direct_upstream_parity(self):
        from server.app.poe2.engine import PobEngine
        from server.app.poe2.application import validate_result
        fixtures = Path(os.environ['POE2_FIXTURE_DIR'])
        engine = PobEngine()
        for source in sorted(fixtures.glob('build-*.xml')):
            with self.subTest(source=source.name):
                expected = json.loads(source.with_suffix('.json').read_text())
                result = engine.calculate(source.read_text())
                validate_result(result)
                for key, value in expected['stats'].items():
                    if isinstance(value, (int, float)):
                        self.assertAlmostEqual(result['stats'][key], value, places=5)
                again = engine.calculate(result['exportCode'])
                self.assertEqual(result['stats'], again['stats'])

    def test_equipment_changes_are_effective_and_next_job_is_clean(self):
        from server.app.poe2.engine import PobEngine
        source = (Path(os.environ['POE2_FIXTURE_DIR']) / 'build-1.xml').read_text()
        engine = PobEngine()
        original = engine.calculate(source)
        changed = engine.calculate(source, {'items': [{'slot': 'Ring 1', 'text':
            'Rarity: Rare\nTest Ring\nGold Ring\n--------\n+50 to maximum Life'}]})
        self.assertGreater(changed['stats']['Life'], original['stats']['Life'])
        restored = engine.calculate(source)
        self.assertEqual(original['stats'], restored['stats'])

    def test_skill_replacement_changes_damage_and_roundtrips(self):
        from server.app.poe2.engine import PobEngine
        source = (Path(os.environ['POE2_FIXTURE_DIR']) / 'build-1.xml').read_text()
        engine = PobEngine()
        original = engine.calculate(source)
        changed = engine.calculate(source, {'skillGroups': [{'index': 1, 'gems': [
            {'name': 'Spark', 'level': 15, 'quality': 0}]}]})
        self.assertNotEqual(original['stats']['CombinedDPS'], changed['stats']['CombinedDPS'])
        self.assertEqual(changed['skills'][0]['gems'][0]['name'], 'Spark')
        again = engine.calculate(changed['exportCode'])
        self.assertEqual(changed['stats'], again['stats'])
        self.assertEqual(changed['outputSha256'], again['inputSha256'])
        self.assertIsInstance(changed['effectiveConfig'], dict)

    def test_passive_allocation_and_removal_use_real_connected_tree(self):
        from server.app.poe2.engine import PobEngine
        fixtures = Path(os.environ['POE2_FIXTURE_DIR'])
        node = json.loads((fixtures / 'build-1.json').read_text())['reachableNode']
        self.assertIsInstance(node, int)
        engine = PobEngine()
        original = engine.calculate((fixtures / 'build-1.xml').read_text())
        changed = engine.calculate(original['exportCode'], {'allocateNodes': [node]})
        self.assertIn(node, changed['allocatedNodes'])
        restored = engine.calculate(changed['exportCode'], {'deallocateNodes': [node]})
        self.assertNotIn(node, restored['allocatedNodes'])
        self.assertEqual(original['stats'], restored['stats'])


if __name__ == '__main__':
    unittest.main()
