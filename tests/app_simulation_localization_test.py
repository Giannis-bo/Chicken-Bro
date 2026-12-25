import copy
import gzip
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from server.app.simulation.localization import LocalizationCatalog, localize_report
from server.app.simulation.report_identity import extract_report_identity, npc_sources_from_html, validate_report_identity


def sample_report():
    return {'engine': {'gameVersion': '12.1.0.69299'},
            'abilities': [{'name': 'fire_blast', 'amount': 100}],
            'buffs': [{'name': 'bloodlust', 'uptime': 50}]}


def sample_raw():
    return {'sim': {'players': [{'stats': [{'name': 'fire_blast', 'id': 2136,
        'spell_name': 'Fire Blast', 'type': 'damage', 'compound_amount': 100,
        'children': [{'name': 'extra', 'id': 57984, 'type': 'damage', 'compound_amount': 25}]}],
        'buffs': [{'name': 'bloodlust', 'spell': 2825, 'uptime': 50}]}]}}


def sample_catalog():
    return LocalizationCatalog({'schemaVersion': 1, 'build': '12.1.0.69299', 'locale': 'zhCN',
        'spells': {'2136': '火焰冲击', '57984': '火焰冲击', '2825': '嗜血'},
        'creatures': {'61029': '原始火元素'}, 'items': {'123': '测试饰品'},
        'spellAliases': {'fire_blast': '火焰冲击', 'bloodlust': '嗜血'},
        'creatureAliases': {'primal_fire_elemental': '原始火元素'}}, 'a' * 64)


class SimulationReportNamesTest(unittest.TestCase):
    build = '12.1.7.71586'
    commit = '6555dfdacb616da4e57ae7e8e7b064d7cb4e3362'

    def localized(self, *, source='ancestor', npc=221177, action='lava_burst', spell=447419,
                  actor='Shaman', build=None, commit=None, buff=False):
        from server.app.simulation.localization import catalog_for_build
        build = build or self.build
        runtime = f'simc:managed:{commit or self.commit}:' + 'd' * 64
        report = {'engine': {'gameVersion': build}, 'actor': {'className': actor},
                  'abilities': [], 'buffs': []}
        raw = {}
        group = 'buffs' if buff else 'abilities'
        if buff:
            raw['buffs'] = [{'name': action, 'spell': spell, 'uptime': 50}]
            report[group].append({'name': action, 'uptime': 50})
        else:
            raw['stats_pets'] = {source: [{'name': action, 'id': spell, 'type': 'damage', 'compound_amount': 7}]}
            report[group].append({'name': f'{source}: {action}', 'amount': 7})
        identity = extract_report_identity({'sim': {'players': [raw]}}, report, {source: npc})
        before = copy.deepcopy((report, identity))
        loc = localize_report(report, identity, catalog_for_build(build), engine_revision=runtime)
        self.assertEqual((report, identity), before)
        label = loc[group][0]
        self.assertEqual((label['spellId'], label['sourceNpcId']), (spell, None if buff else npc))
        return loc['status'], label

    def test_source_rules_keep_verified_spell_and_npc_identifiers(self):
        for source, npc, token, spell, expected in (
            ('ancestor', 221177, 'lava_burst', 447419, '先祖：熔岩爆裂'),
            ('ancestor', 221177, 'chain_lightning', 447425, '先祖：闪电链'),
            ('primal_fire_elemental', 61029, 'fire_blast', 57984, '原始火元素：火焰冲击'),
            ('primal_storm_elemental', 77942, 'wind_gust', 157331, '原始风暴元素：呼啸狂风'),
        ):
            with self.subTest(source=source, action=token):
                status, row = self.localized(source=source, npc=npc, action=token, spell=spell)
                self.assertEqual((status, row['method'], row['text']), ('complete', 'engine_rule', expected))

    def test_same_build_preserves_the_prior_and_verified_new_runtime_labels(self):
        original = self.localized()
        self.assertEqual(original[0], 'complete')
        self.assertEqual(self.localized(commit='3071974863886fe9e79f88f6c6b2dad9f69034e3'), original)

    def test_missing_wrong_or_unbound_identity_is_not_guessed(self):
        for changes in ({'npc': None}, {'npc': 1999999999}, {'actor': 'Mage'}, {'commit': 'b' * 40},
                        {'source': 'ancestor_extra'}, {'spell': 1999999999}):
            with self.subTest(changes=changes):
                status, row = self.localized(**changes)
                self.assertEqual(status, 'partial')
                self.assertIn('未匹配', row['text'])
        self.assertEqual(self.localized(build='12.1.0.69299')[0], 'partial')
        self.assertEqual(self.localized(build='12.1.0.69299',
            commit='f50a2121bf894570146507496f3e113bff68e445')[0], 'complete')

    def test_augmentation_source_without_a_game_npc_stays_scoped_to_evokers(self):
        for actor, expected in (('Evoker', 'complete'), ('Mage', 'partial')):
            status, row = self.localized(actor=actor, source='duplicate', npc=None,
                                         action='eruption', spell=1259172)
            self.assertEqual(status, expected)
            if actor == 'Evoker':
                self.assertEqual(row['text'], '复制：喷发')

    def test_same_source_token_for_two_demon_variants_requires_exact_npc(self):
        for npc, name in ((226268, '阴暗恶犬'), (226269, '灼焦恶犬')):
            status, row = self.localized(actor='Warlock', source='vilefiend', npc=npc,
                                        action='bile_spit', spell=267997)
            self.assertEqual((status, row['text']), ('complete', name + '：胆汁喷吐'))

    def test_engine_only_buffs_cannot_claim_an_unknown_spell_or_another_class(self):
        for actor, token, spell, expected in (
            ('Warlock', 'pet_movement', None, '宠物移动'),
            ('Death Knight', 'mid1_4pc_buff', 1269322, '冰霜死亡骑士'),
        ):
            status, row = self.localized(actor=actor, buff=True, action=token, spell=spell)
            self.assertEqual((status, row['method']), ('complete', 'engine_rule'))
            self.assertIn(expected, row['text'])
            self.assertEqual(self.localized(actor=actor, buff=True, action=token, spell=1999999999)[0], 'partial')
            self.assertEqual(self.localized(actor='Priest', buff=True, action=token, spell=spell)[0], 'partial')

    def test_report_rule_digest_version_and_unique_keys_are_validated(self):
        root = Path('server/app/simulation/data/localization') / self.build
        rules = json.loads((root / 'report-rules.json').read_bytes())
        self.assertTrue(rules['sources'])
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            data = sample_catalog().data
            data['build'] = self.build
            data['engineRules'] = {'build': self.build, 'sourceCommit': self.commit,
                                   'syntheticAbilities': {}, 'legacyAliases': {}}
            packed = gzip.compress(json.dumps(data).encode(), mtime=0)
            (folder / 'catalog.json.gz').write_bytes(packed)
            manifest = {'build': self.build, 'locale': 'zhCN', 'sha256': hashlib.sha256(packed).hexdigest()}
            def load(obj, corrupt=False):
                raw = json.dumps(obj).encode()
                manifest['reportRulesSha256'] = hashlib.sha256(raw).hexdigest()
                (folder / 'manifest.json').write_text(json.dumps(manifest))
                (folder / 'report-rules.json').write_bytes(raw + (b' ' if corrupt else b''))
                return LocalizationCatalog.load(folder, self.build)
            self.assertNotEqual(load(rules).revision, manifest['sha256'])
            with self.assertRaises(ValueError):
                load(rules, corrupt=True)
            for changes in ({'build': '12.1.0.69299'}, {'sourceCommit': 'a' * 40},
                            {'sources': rules['sources'] * 2}, {'buffs': [['Warlock', 'abc', True, '测试']]}):
                with self.assertRaises(ValueError):
                    load({**rules, **changes})


class SimulationLocalizationTest(unittest.TestCase):
    def test_coverage_rejects_changed_html_and_mismatched_runtime_identity(self):
        import contextlib
        import io
        from scripts.verify_simc_localization_matrix import analyze
        from tests.app_simulation_report_test import report_fixture
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); raw = json.dumps(report_fixture()).encode()
            html = b'<a href="https://www.wowhead.com/npc=61029">pet</a>'
            (root/'report.json').write_bytes(raw); (root/'report.html').write_bytes(html)
            runtime = 'simc:managed:' + 'a' * 40 + ':' + 'b' * 64
            row = {'returnCode': 0, 'report': 'report.json', 'profile': 'simc-' + 'a' * 40 + '/profiles/MID1/test.simc',
                   'reportSha256': hashlib.sha256(raw).hexdigest(), 'runtimeRevision': runtime,
                   'html': 'report.html', 'htmlStatus': 'present', 'htmlSha256': hashlib.sha256(html).hexdigest()}
            collection = {'engineSourceCommit': 'a' * 40, 'binarySha256': 'b' * 64, 'archiveSha256': 'c' * 64,
                          'runtimeRevision': runtime, 'records': [row]}
            for case in ('valid', 'html', 'runtime', 'archive'):
                changed = copy.deepcopy(collection)
                (root/'report.html').write_bytes(html + (b'changed' if case == 'html' else b''))
                if case == 'runtime': changed['records'][0]['runtimeRevision'] = 'other'
                if case == 'archive': changed['records'][0]['profile'] = 'simc-' + 'd' * 40 + '/profiles/MID1/test.simc'
                (root/'collection.json').write_text(json.dumps(changed))
                with contextlib.redirect_stdout(io.StringIO()): result = analyze(root)
                self.assertEqual('analysisError' in result['records'][0], case != 'valid', case)

    def test_healing_and_absorption_identities_follow_the_healing_metric(self):
        report = sample_report(); report['metric'] = {'name': 'hps'}
        raw = sample_raw(); raw['sim']['players'][0]['stats'][0]['type'] = 'absorb'
        identity = extract_report_identity(raw, report)
        self.assertEqual(identity['abilities'][0]['spellId'], 2136)
        self.assertTrue(validate_report_identity(identity, report))

    def test_version_bound_rules_never_mistake_auto_attack_markers_for_game_spells(self):
        from server.app.simulation.localization import catalog_for_build
        catalog = catalog_for_build('12.1.0.69299')
        runtime = 'simc:managed:f50a2121bf894570146507496f3e113bff68e445:' + 'b' * 64
        report = sample_report(); report['abilities'][0]['name'] = 'main_hand'
        raw = sample_raw(); raw['sim']['players'][0]['stats'][0].update(name='main_hand', id=1)
        identity = extract_report_identity(raw, report)
        label = localize_report(report, identity, catalog, engine_revision=runtime)['abilities'][0]
        self.assertEqual(label['text'], '主手自动攻击')
        self.assertEqual(label['method'], 'engine_rule')
        self.assertIsNone(label['spellId'])
        self.assertEqual(identity['abilities'][0]['spellId'], 1)
        self.assertEqual(localize_report(report, identity, catalog)['abilities'][0]['status'], 'unresolved')

    def test_known_legacy_report_keeps_verified_names_without_inventing_ids(self):
        from server.app.simulation.localization import catalog_for_build
        report = json.loads(Path('tests/fixtures/simc/giannis_elemental_report.json').read_text(encoding='utf-8'))
        before = copy.deepcopy(report)
        names = localize_report(report, None, catalog_for_build(report['engine']['gameVersion']),
            engine_revision='simc:managed:f50a2121bf894570146507496f3e113bff68e445:' + 'b' * 64)
        self.assertEqual(names['status'], 'legacy')
        for group in ('abilities', 'buffs'):
            self.assertTrue(all(label['status'] == 'legacy' and label['spellId'] is None for label in names[group]))
        self.assertEqual(report, before)

    def test_sidecar_cannot_be_reused_for_other_metrics_with_the_same_tokens(self):
        report = sample_report(); identity = extract_report_identity(sample_raw(), report)
        report['abilities'][0]['amount'] = 200
        self.assertFalse(validate_report_identity(identity, report))

    def test_html_embedded_report_templates_preserve_safe_npc_metadata(self):
        html = '<script>render(`<a href="https://www.wowhead.com/npc=61029">primal_fire_elemental</a>`)</script>'
        self.assertEqual(npc_sources_from_html(html), {'primal_fire_elemental': 61029})

    def test_public_localization_is_opt_in_and_does_not_mutate_persisted_metrics(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from tests.app_simulation_report_test import report_fixture
        from server.app.simulation.report import normalize_simc_report
        from server.app.simulation.application import public_simulation_report
        identity = {}
        report = normalize_simc_report(json.dumps(report_fixture()), expected_actor='Stormsample', identity_sink=identity)
        stored = {'report': report, 'reportIdentity': identity}
        before = copy.deepcopy(stored)
        view = SimpleNamespace(result=SimpleNamespace(result=stored, runtime_revision='r', primary_metric_name=report['metric']['name'], primary_metric_value=report['metric']['value']))
        self.assertEqual(public_simulation_report(view), report)
        with patch('server.app.simulation.localization.catalog_for_build', return_value=sample_catalog()):
            localized = public_simulation_report(view, localized=True)
        self.assertEqual(localized['schemaVersion'], 2)
        self.assertEqual(localized['metric'], report['metric'])
        self.assertEqual(localized['abilities'], report['abilities'])
        self.assertNotIn('reportIdentity', localized)
        self.assertEqual(stored, before)

    def test_aggregate_report_and_sidecar_roundtrip_public_localization_after_sort_and_limit(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from tests.app_simulation_report_test import report_fixture
        from server.app.simulation.application import public_simulation_report, SimulationApplicationError
        from server.app.simulation.phase_evidence import aggregate_reports, aggregate_identity
        from server.app.simulation.report import normalize_simc_report
        for amounts in ([1e16, 1, 1], [5] * 258):
            with self.subTest(rows=len(amounts)):
                reports, identities = [], []
                for part in (0, 1):
                    raw = report_fixture()
                    actor = raw['sim']['players'][0]
                    actor['stats'] = [{'name': f'fire_blast_{index}', 'id': 2136, 'type': 'damage',
                                       'compound_amount': amount} for index, amount in enumerate(amounts)
                                      if index % 2 == part]
                    actor['buffs'][0]['spell'] = 2825
                    identity = {}
                    reports.append(normalize_simc_report(json.dumps(raw), expected_actor='Stormsample',
                                                         identity_sink=identity))
                    identities.append(identity)
                phase = {'dps': {'mean': 5000, 'error95': 12}, 'iterations': 2, 'durationSeconds': 20}
                report = aggregate_reports(reports, phase)
                identity = aggregate_identity(identities, report)
                stored = {'report': report, 'reportIdentity': identity}
                view = SimpleNamespace(result=SimpleNamespace(result=stored, primary_metric_name='dps',
                                                            primary_metric_value=5000, runtime_revision='r'))
                with patch('server.app.simulation.localization.catalog_for_build', return_value=sample_catalog()):
                    localized = public_simulation_report(view, localized=True)
                self.assertEqual(localized['localization']['status'], 'complete')
                self.assertEqual(len(localized['abilities']), min(256, len(amounts)))
                self.assertEqual(localized['abilities'], report['abilities'])
                self.assertAlmostEqual(sum(row['portion'] for row in localized['abilities']), 100)
                view.result.primary_metric_value = 5001
                with self.assertRaises(SimulationApplicationError):
                    public_simulation_report(view, localized=True)

    def test_parser_keeps_private_identifiers_without_expanding_the_v1_report(self):
        from tests.app_simulation_report_test import report_fixture
        from server.app.simulation.worker import RawSimulationExecution, SimulationResultParser
        raw = report_fixture()
        raw['sim']['players'][0]['stats'][0]['id'] = 188196
        metric = SimulationResultParser().parse(RawSimulationExecution(0, '', '', 'r', report_json=json.dumps(raw)), expected_actor='Stormsample')
        self.assertTrue(validate_report_identity(metric.report_identity, metric.report))
        self.assertTrue(any(row['spellId'] == 188196 for row in metric.report_identity['abilities']))
        self.assertEqual(metric.report['schemaVersion'], 1)
        self.assertNotIn('spellId', metric.report['abilities'][0])

    def test_ambiguous_alias_does_not_pick_one_candidate(self):
        catalog = sample_catalog(); catalog.data['spellAliases']['fire_blast'] = None
        result = localize_report(sample_report(), None, catalog)
        self.assertEqual(result['abilities'][0]['status'], 'ambiguous')
        self.assertNotEqual(result['abilities'][0]['text'], '火焰冲击')

    def test_ids_and_children_survive_without_adding_child_damage(self):
        report = sample_report(); before = copy.deepcopy(report)
        identity = extract_report_identity(sample_raw(), report)
        self.assertEqual(identity['abilities'][0]['spellId'], 2136)
        self.assertEqual(identity['abilities'][0]['children'][0]['spellId'], 57984)
        self.assertEqual(identity['buffs'][0]['spellId'], 2825)
        self.assertTrue(validate_report_identity(identity, report))
        self.assertEqual(report, before)

    def test_id_takes_precedence_over_an_unrelated_internal_alias(self):
        report = sample_report(); raw = sample_raw()
        raw['sim']['players'][0]['stats'][0]['name'] = 'misleading_alias'
        report['abilities'][0]['name'] = 'misleading_alias'
        result = localize_report(report, extract_report_identity(raw, report), sample_catalog())
        self.assertEqual(result['abilities'][0]['text'], '火焰冲击')
        self.assertEqual(result['abilities'][0]['method'], 'spell_id')
        self.assertEqual(result['status'], 'complete')

    def test_missing_id_never_reuses_a_different_spell_alias(self):
        report = sample_report(); identity = extract_report_identity(sample_raw(), report)
        identity['abilities'][0]['spellId'] = 999999
        result = localize_report(report, identity, sample_catalog())
        self.assertEqual(result['abilities'][0]['status'], 'unresolved')
        self.assertIn('999999', result['abilities'][0]['text'])
        self.assertEqual(result['status'], 'partial')

    def test_wrong_build_is_not_silently_filled_from_current_names(self):
        report = sample_report(); report['engine']['gameVersion'] = '12.0.0.1'
        result = localize_report(report, None, sample_catalog())
        self.assertEqual(result['status'], 'unavailable')
        self.assertIsNone(result['catalogRevision'])

    def test_legacy_names_are_distinct_from_verified_ids(self):
        result = localize_report(sample_report(), None, sample_catalog())
        self.assertEqual(result['abilities'][0]['text'], '火焰冲击')
        self.assertEqual(result['abilities'][0]['status'], 'legacy')
        self.assertIsNone(result['abilities'][0]['spellId'])
        self.assertEqual(result['status'], 'legacy')

    def test_pet_ids_are_extracted_only_from_unambiguous_simc_links(self):
        html = '<a href="https://www.wowhead.com/npc=61029">primal_fire_elemental</a>'
        self.assertEqual(npc_sources_from_html(html), {'primal_fire_elemental': 61029})
        ambiguous = html + '<a href="https://www.wowhead.com/npc=999">primal_fire_elemental</a>'
        self.assertEqual(npc_sources_from_html(ambiguous), {})
        self.assertEqual(npc_sources_from_html('<a href="https://bad.test/npc=61029">pet</a>'), {})

    def test_pet_source_is_kept_separate_from_the_player_spell(self):
        report = sample_report(); raw = sample_raw(); actor = raw['sim']['players'][0]
        actor['stats_pets'] = {'primal_fire_elemental': actor.pop('stats')}
        report['abilities'][0]['name'] = 'primal_fire_elemental: fire_blast'
        identity = extract_report_identity(raw, report, {'primal_fire_elemental': 61029})
        result = localize_report(report, identity, sample_catalog())
        self.assertEqual(result['abilities'][0]['text'], '原始火元素：火焰冲击')
        self.assertEqual(result['abilities'][0]['sourceNpcId'], 61029)

    def test_identity_cannot_be_reordered_or_attached_to_another_report(self):
        report = sample_report(); identity = extract_report_identity(sample_raw(), report)
        identity['abilities'][0]['token'] = 'different_spell'
        self.assertFalse(validate_report_identity(identity, report))
        with self.assertRaises(ValueError): localize_report(report, identity, sample_catalog())

    def test_catalog_loader_checks_hash_build_and_locale(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); data = sample_catalog().data
            packed = gzip.compress(json.dumps(data).encode(), mtime=0)
            (root/'catalog.json.gz').write_bytes(packed)
            manifest = {'build': data['build'], 'locale': 'zhCN', 'sha256': hashlib.sha256(packed).hexdigest()}
            (root/'manifest.json').write_text(json.dumps(manifest))
            catalog = LocalizationCatalog.load(root, data['build'])
            self.assertEqual(catalog.data['spells']['2825'], '嗜血')
            with self.assertRaises(ValueError): LocalizationCatalog.load(root, '12.0.0.1')
            (root/'catalog.json.gz').write_bytes(packed + b'changed')
            with self.assertRaises(ValueError): LocalizationCatalog.load(root, data['build'])


if __name__ == '__main__': unittest.main()
