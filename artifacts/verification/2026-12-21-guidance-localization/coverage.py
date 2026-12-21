"""Additional offline cases and comparison of unchanged raw reports. Run on the cloud."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile

from server.app.simulation.readiness import inspect_managed_simc_runtime
from server.app.simulation.report import normalize_simc_report
from server.app.simulation.report_identity import npc_sources_from_html
from server.app.simulation.localization import catalog_for_build, localize_report
from server.app.simulation.specializations import SIMULATION_SPECS

ARCHIVE = '3e17702b5b963b8eef6453db823409ec3222070ed2e02a85fa5b66f30e526fbf'
BINARY = '744eae235e213207513a6915f43b3d4519324b218c88b1c35f2146b5a8ca7755'
BUILD = '12.1.7.71535'
VARIANTS = ('Hunter_Marksmanship', 'Hunter_Survival', 'Mage_Arcane', 'Mage_Arcane_Sunfury',
            'Mage_Fire', 'Mage_Fire_Frostfire', 'Mage_Frost', 'Mage_Frost_Frostfire')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def runtime():
    return inspect_managed_simc_runtime({'WOW_SIMC_BIN':'/opt/wow-simc/current/simc'})


def inputs(archive, engine):
    def character(profile):
        # Let the installed engine construct its default action list.
        return re.sub(r'(?m)^(?:actions[^=\n]*|talents|class_talents|hero_talents|spec_talents|omnium_talents)=.*$',
                      '', profile)

    assert sha(archive.read_bytes()) == ARCHIVE
    with tarfile.open(archive) as source:
        def read(tier, name):
            member = f'simc-{engine.source_commit}/profiles/{tier}/{tier}_{name}.simc'
            profile = source.extractfile(member).read().decode()
            assert not re.search(r'(?m)^\s*(?:input|armory|guild|copy|profileset\..*)\s*=', profile)
            return profile

        evoker = character(read('MID1', 'Evoker_Devastation')).replace('spec=devastation', 'spec=augmentation')
        yield 'Augmentation', evoker.replace('MID1_Evoker_Devastation_SC', 'supplement_Augmentation') + '\nload_default_talents=1\n'
        for name in VARIANTS:
            talents = re.findall('(?m)^talents=.+$', read('MID2', name))
            assert len(talents) == 1
            yield name, character(read('MID1', name)) + '\n' + talents[0] + '\n'


def supplement(archive, output):
    engine = runtime()
    assert engine.binary_sha256 == BINARY
    output.mkdir(mode=0o700)
    results = []
    for name, profile in inputs(archive, engine):
        for targets in (1, 5):
            path = output / f'{name}-{targets}'
            raw_path, html = path.with_suffix('.json'), path.with_suffix('.html')
            command = [str(engine.binary_path), '-', 'iterations=100', 'max_time=60', 'vary_combat_length=0.2',
                       'threads=1', 'seed=69299', 'fight_style=Patchwerk', f'desired_targets={targets}',
                       'item_db_source=local', f'json={raw_path},full_states=0', f'html={html}', 'report_details=1']
            subprocess.run(command, capture_output=True, text=True, input=profile, cwd=output, timeout=45, check=True)
            assert runtime() == engine
            raw = raw_path.read_bytes()
            expected = re.search(r'(?m)^(?:mage|hunter|evoker)="([^"]+)"', profile)[1]
            identity = {}
            report = normalize_simc_report(raw, expected_actor=expected, identity_sink=identity,
                                           npc_sources=npc_sources_from_html(html.read_text()))
            assert report['engine']['gameVersion'] == BUILD and report['metric']['value'] > 0
            actor = report['actor']
            if name == 'Augmentation':
                assert actor['specialization'] == name
            loc = localize_report(report, identity, catalog_for_build(BUILD), engine_revision=engine.runtime_revision)
            assert loc['status'] == 'complete'
            assert all(re.search('[\u3400-\u9fff]', row['text']) and not re.search('[A-Za-z]|未匹配', row['text'])
                       for key in ('abilities','buffs') for row in loc[key])
            results.append(dict(name=name, targets=targets, profileSha256=sha(profile.encode()),
                                reportSha256=sha(raw), htmlSha256=sha(html.read_bytes()),
                                specialization=actor['className'] + '/' + actor['specialization'],
                                metric=report['metric']['value'], abilities=len(loc['abilities']), buffs=len(loc['buffs'])))
    return results


def compare(before, after):
    old, new = [json.loads(f.read_bytes()) for f in (before, after)]
    assert old['archiveSha256'] == new['archiveSha256'] == ARCHIVE
    assert old['runtimeRevision'] == new['runtimeRevision'] == runtime().runtime_revision
    assert not new['missing'] and not new['latinLabels']
    pairs = list(zip(old['records'], new['records'], strict=True))
    assert len(pairs) == 194
    fields = ('profile','targets','profileSha256','returnCode','reportSha256','htmlSha256','metric','engine','actor')
    assert all(a.get(k) == b.get(k) for a, b in pairs for k in fields)
    ok = [b for a, b in pairs if b['returnCode'] == 0]
    assert all(b.get('localizationStatus') == 'complete' and b['metric']['value'] > 0
               and b['engine']['gameVersion'] == BUILD for b in ok)
    failed = Counter(b['returnCode'] for _, b in pairs if b['returnCode'])
    summary = {'attempts':len(pairs), 'completed':len(ok), 'rejectedByEngine':dict(failed),
               'partialBefore':sum(a.get('localizationStatus') == 'partial' for a, _ in pairs),
               'rowsBefore':old['counts'], 'rowsAfter':new['counts'], 'missingAfter':0,
               'sameRawReportsAndMetrics':True,
               'inputDigest':sha(json.dumps([[b.get(k) for k in fields[:6]] for _, b in pairs]).encode())}
    return summary, {b['actor']['className'] + '/' + b['actor']['specialization'] for b in ok}


def main(archive, extra, old_default, new_default, old_starter, new_starter):
    assert __debug__
    normal, specs = compare(old_default, new_default)
    starter, other = compare(old_starter, new_starter)
    cases = supplement(archive, extra)
    specs.update(other)
    specs.update(item['specialization'] for item in cases)
    assert {tuple(s.lower().replace(' ', '_').split('/')) for s in specs} == SIMULATION_SPECS
    assert len(cases) == 18
    record = dict(runtime=runtime().runtime_revision, sourceArchiveSha256=ARCHIVE, build=BUILD,
                  revision=catalog_for_build(BUILD).revision, profiles=normal, defaultTalents=starter,
                  supplement=dict(completed=len(cases), missingAfter=0,
                                  inputDigest=sha(json.dumps(cases, sort_keys=True).encode()),
                                  abilities=sum(c['abilities'] for c in cases), buffs=sum(c['buffs'] for c in cases)),
                  specializations=sorted(specs))
    (extra/'coverage.json').write_text(json.dumps(record, indent=2) + '\n')
    print(len(specs), 'supported specs', normal['completed'], starter['completed'], len(cases),
          'reports all localized, original metrics unchanged')


if __name__ == '__main__':
    main(*(Path(s).resolve() for s in sys.argv[1:]))
