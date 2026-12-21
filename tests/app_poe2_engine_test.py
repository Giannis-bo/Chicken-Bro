import base64
import unittest
import zlib


class Poe2InputTests(unittest.TestCase):
    def test_duplicating_a_release_label_does_not_verify_an_unrelated_installation(self):
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from server.app.poe2.engine import PobEngine, RELEASE_VERSION
        with TemporaryDirectory() as folder, patch.dict(os.environ, {'POE2_ENGINE_VERSION': RELEASE_VERSION}):
            (Path(folder) / 'src').mkdir()
            (Path(folder) / 'src/HeadlessWrapper.lua').write_text('wrong wrapper')
            with self.assertRaisesRegex(RuntimeError, 'POE2_ENGINE_VERSION_MISMATCH'):
                PobEngine(root=folder, lua='/bin/true').require_available()

    def test_unknown_installation_and_missing_tree_are_rejected_before_lua(self):
        import os
        from unittest.mock import patch
        from server.app.poe2.engine import LEGACY_VERSION, PobEngine, calculation_version
        xml = '<PathOfBuilding2><Build/><Tree><Spec treeVersion="1_0"/></Tree></PathOfBuilding2>'
        with patch.dict(os.environ, {'POE2_ENGINE_VERSION': 'typo'}):
            with self.assertRaisesRegex(RuntimeError, 'POE2_ENGINE_VERSION_MISMATCH'):
                PobEngine(root='/not-an-installation').calculate(xml)
            with self.assertRaisesRegex(RuntimeError, 'POE2_ENGINE_VERSION_MISMATCH'):
                calculation_version('unrecorded')
        with patch.dict(os.environ, {'POE2_ENGINE_VERSION': LEGACY_VERSION}):
            with self.assertRaisesRegex(ValueError, 'POE2_TREE_VERSION_UNSUPPORTED'):
                PobEngine(root='/not-an-installation').calculate('<PathOfBuilding2><Build/></PathOfBuilding2>')

    def test_output_export_must_resolve_to_the_same_active_tree(self):
        import json
        import os
        from pathlib import Path
        from types import SimpleNamespace
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from server.app.poe2.engine import PobEngine, RELEASE_VERSION
        xml = ('<PathOfBuilding2><Build/><Tree activeSpec="2">'
               '<Spec treeVersion="0_5"/><Spec treeVersion="1_0"/></Tree></PathOfBuilding2>')
        def run(_command, **kwargs):
            Path(kwargs['env']['POE2_OUTPUT']).write_text(json.dumps({
                'summary': {'treeVersion': '1_0'}, 'exportXml': xml.replace('activeSpec="2"', 'activeSpec="1"')}))
            return SimpleNamespace(returncode=0)
        with TemporaryDirectory() as folder, patch.dict(os.environ, {
                'POE2_ENGINE_VERSION': RELEASE_VERSION, 'POE2_ENGINE_LOCK': str(Path(folder) / 'unit.lock')}), \
                patch.object(PobEngine, 'require_available'), \
                patch('server.app.poe2.engine.subprocess.run', side_effect=run):
            (Path(folder) / 'src').mkdir()
            (Path(folder) / 'src/HeadlessWrapper.lua').touch()
            with self.assertRaisesRegex(ValueError, 'POE2_TREE_VERSION_MISMATCH'):
                PobEngine(root=folder, lua='/bin/true').calculate(xml)

    def test_version_uses_active_tree_and_never_the_build_file_format(self):
        from server.app.poe2.engine import active_tree_version
        xml = ('<PathOfBuilding2><Build targetVersion="0_1"/><Tree activeSpec="2">'
               '<Spec treeVersion="0_5"/><Spec treeVersion="1_0"/></Tree></PathOfBuilding2>')
        self.assertEqual(active_tree_version(xml), '1_0')
        self.assertEqual(active_tree_version(xml.replace('activeSpec="2"', 'activeSpec="1"')), '0_5')
        for invalid in ('0', '3', '-1', '2.0', 'not-selected'):
            with self.assertRaisesRegex(ValueError, 'POE2_ACTIVE_SPEC_INVALID'):
                active_tree_version(xml.replace('activeSpec="2"', f'activeSpec="{invalid}"'))

    def test_archive_has_its_own_binary_libraries_and_never_falls_forward(self):
        from unittest.mock import patch
        import os
        from server.app.poe2.engine import (LEGACY_VERSION, RELEASE_VERSION, PobEngine,
                                            pinned_engine, calculation_version)
        with patch.dict(os.environ, {'POE2_ENGINE_VERSION': RELEASE_VERSION, 'POE2_LUA_PATH': '/release',
                                     'POE2_LEGACY_RUNTIME_ROOT': '/archive'}):
            current = PobEngine()
            archive = pinned_engine(current, LEGACY_VERSION)
            self.assertEqual(archive.version, LEGACY_VERSION)
            self.assertEqual(archive.lua, '/archive/root/usr/bin/luajit')
            self.assertIn('/archive/pob/', archive.child_environment()['LUA_PATH'])
            self.assertEqual(current.child_environment()['LUA_PATH'], '/release')
            self.assertEqual(calculation_version(LEGACY_VERSION), LEGACY_VERSION)
            with self.assertRaisesRegex(RuntimeError, 'POE2_ENGINE_VERSION_MISMATCH'):
                pinned_engine(current, LEGACY_VERSION + '../')
            with self.assertRaisesRegex(ValueError, 'POE2_TREE_VERSION_UNSUPPORTED'):
                current.calculate('<PathOfBuilding2><Build/><Tree><Spec treeVersion="2_0"/></Tree></PathOfBuilding2>')
            with patch.dict(os.environ, {'POE2_LEGACY_RUNTIME_ROOT': ''}):
                with self.assertRaisesRegex(RuntimeError, 'POE2_LEGACY_ENGINE_UNAVAILABLE'):
                    current.calculate('<PathOfBuilding2><Build/><Tree><Spec treeVersion="0_5"/></Tree></PathOfBuilding2>')

    def decoder(self):
        from server.app.poe2.engine import decode_build
        return decode_build

    def test_read_only_tree_can_queue_longer_without_extending_total_budget_or_worker_lease(self):
        from unittest.mock import patch
        from server.app.poe2.engine import engine_time_budget
        for tree, waited, lock_limit, process_limit in ((False, 9, 10, 45), (True, 3, 30, 45), (True, 24, 30, 31)):
            with patch('server.app.poe2.engine.time.monotonic',side_effect=[100,100+waited]), \
                    patch('server.app.poe2.engine.engine_slot') as slot:
                with engine_time_budget(view_tree=tree) as available:
                    self.assertEqual(available,process_limit)
                slot.assert_called_once_with(lock_limit)

    def test_tree_does_not_start_when_the_budget_has_elapsed(self):
        from unittest.mock import patch
        from server.app.poe2.engine import engine_time_budget
        with patch('server.app.poe2.engine.time.monotonic',side_effect=[0,55]), \
                patch('server.app.poe2.engine.engine_slot'), self.assertRaisesRegex(RuntimeError,'POE2_ENGINE_BUSY'):
            with engine_time_budget(view_tree=True):
                self.fail('exhausted deadline must not start a process')

    def test_queue_and_runtime_are_measured_separately_even_if_the_slot_is_busy(self):
        from unittest.mock import patch
        from server.app.poe2.engine import engine_time_budget
        name = 'server.app.poe2.engine'
        with self.assertLogs(name, level='INFO') as logs, patch(name + '.engine_slot'), \
                patch(name + '.time.perf_counter', side_effect=[1, 3, 6]):
            with engine_time_budget(view_tree=True):
                pass
        self.assertIn('kind=tree wait_ms=2000 execute_ms=3000 outcome=completed', logs.output[0])
        with self.assertLogs(name, level='INFO') as logs, \
                patch(name + '.engine_slot', side_effect=RuntimeError('POE2_ENGINE_BUSY')), \
                patch(name + '.time.perf_counter', side_effect=[1, 11]), \
                self.assertRaisesRegex(RuntimeError, 'POE2_ENGINE_BUSY'):
            with engine_time_budget(view_tree=False):
                self.fail('must not execute')
        self.assertIn('kind=calculation wait_ms=10000 execute_ms=0 outcome=busy', logs.output[0])

    def test_share_codes_and_pasted_xml_use_the_same_input_bytes(self):
        xml = '<PathOfBuilding2><Build/><Tree><Spec treeVersion="1_0"/></Tree></PathOfBuilding2>'
        for boundary in ('\n','\r\n',' \t'):
            code = base64.urlsafe_b64encode(zlib.compress((xml + boundary).encode())).decode()
            self.assertEqual(self.decoder()(code), self.decoder()(xml + boundary))

    def test_share_code_restores_xml_without_changing_build(self):
        xml = '<PathOfBuilding2><Build level="90" className="Monk"/></PathOfBuilding2>'
        code = base64.urlsafe_b64encode(zlib.compress(xml.encode())).decode().rstrip('=')
        self.assertEqual(self.decoder()(code), xml)

    def test_rejects_url_and_non_build_xml(self):
        for value in ('https://example.com/build', '<root/>', '<PathOfBuilding2/>junk',
                      '<PathOfBuilding><Build level="90"/></PathOfBuilding>'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.decoder()(value)

    def test_entity_and_oversized_expansion_rejected(self):
        for xml in ('<!DOCTYPE x [<!ENTITY foo SYSTEM "file:///etc/passwd">]><PathOfBuilding>&foo;</PathOfBuilding>',
                    '<PathOfBuilding>' + 'x' * 2_100_000 + '</PathOfBuilding>'):
            code = base64.urlsafe_b64encode(zlib.compress(xml.encode())).decode()
            with self.assertRaises(ValueError):
                self.decoder()(code)

    def test_safe_changes_do_not_accept_paths_code_or_arbitrary_config(self):
        from server.app.poe2.engine import validate_changes
        for changes in ({'lua': 'os.execute("x")'}, {'items': [{'slot': '../x', 'text': 'x'}]},
                        {'config': {'customMods': '100000% more Damage'}}, {'level': 101}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_changes(changes)

    def test_crafting_link_encodes_item_without_executable_url(self):
        from server.app.poe2.engine import crafting_import_link
        from urllib.parse import parse_qs, urlsplit
        item = 'Rarity: Rare\n测试 & Sword\n--------\n+50 to maximum Life'
        link = crafting_import_link(item)
        url = urlsplit(link)
        self.assertEqual(url.scheme, 'https')
        self.assertEqual(url.netloc, 'beta.craftofexile.com')
        self.assertEqual(parse_qs(url.query), {'game': ['poe2'], 'eimport': [item]})


if __name__ == '__main__':
    unittest.main()
