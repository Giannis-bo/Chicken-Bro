"""Exercise cloud SimC with three upstream profiles and independent entry/rank input."""
from pathlib import Path
import hashlib
import json
import math
import re
import subprocess
import sys

sys.path.insert(0, str(Path.cwd()))
from server.app.simulation.report import normalize_simc_report
from server.app.simulation.localization import catalog_for_build, localize_report
from server.app.simulation.talent_editor import edit_talents, TalentEditError

commit = '3071974863886fe9e79f88f6c6b2dad9f69034e3'
build = '12.1.7.71586'
root = Path(sys.argv[1]).resolve()
binary = Path('/opt/wow-simc/releases') / commit / 'simc'
digest = hashlib.sha256(binary.read_bytes()).hexdigest()
assert (binary.parent / 'binary.sha256').read_text().strip() == digest
version = f'simc:managed:{commit}:{digest}'
catalog = catalog_for_build(build)
assert catalog and catalog.data['engineRules']['sourceCommit'] == '6555dfdacb616da4e57ae7e8e7b064d7cb4e3362'
profiles = root / 'tooling/simc/profiles/MID2'
records = []
for name, profile in (
    ('enhancement', profiles / 'MID2_Shaman_Enhancement.simc'),
    ('protection', profiles / 'MID2_Paladin_Protection.simc'),
    ('upstream-devourer', profiles / 'MID2_Demon_Hunter_Devourer.simc'),
    ('devourer', profiles / 'MID2_Demon_Hunter_Devourer.simc'),
    ('independent', root / 'work/independent-split.simc'),
):
    data = profile.read_bytes()
    if name == 'devourer':
        corrected = json.loads(Path('tests/fixtures/simc/devourer_engine_export_71586.json').read_text())
        data, count = re.subn(rb'(?m)^talents=.*$', b'talents=' + corrected['talents'].encode(), data)
        assert count == 1
    output = root / 'work' / f'{name}-engine.json'
    args = [str(binary), '-', 'iterations=100', 'max_time=60', 'threads=1', 'item_db_source=local',
            'seed=71586', f'json={output},full_states=0', 'report_details=1']
    if name == 'enhancement':
        args.append('raid_events=adds,count=3,first=15,cooldown=30,duration=10')
    with (root / 'work' / f'{name}-engine.log').open('w') as log:
        subprocess.run(args, input=data, stdout=log, stderr=log, cwd=root / 'work', timeout=120, check=True)
    raw = output.read_bytes()
    actor = json.loads(raw)['sim']['players'][0]
    dps = actor['collected_data']['dps']['mean']
    assert dps > 0 and math.isfinite(dps)
    identity = {}
    report = normalize_simc_report(raw, expected_actor=actor['name'], identity_sink=identity)
    assert report['engine']['gameVersion'] == build
    localized = localize_report(report, identity, catalog, engine_revision=version)
    assert localized['catalogRevision'] == catalog.revision
    assert localized['status'] in ('partial', 'complete')
    entry = {'case': name, 'build': build, 'engineRevision': version, 'dps': dps,
             'profileSha256': hashlib.sha256(data).hexdigest(), 'reportSha256': hashlib.sha256(raw).hexdigest(),
             'localization': localized['status']}
    if name.endswith('devourer'):
        character = {'classKey': 'demon_hunter', 'specKey': 'devourer', 'level': 90}
        talents = {'string': actor['talents']}
        try:
            edited = edit_talents(talents, character, version, talents)
        except TalentEditError as exc:
            assert name == 'upstream-devourer' and exc.code == 'TALENT_PREREQUISITE_INVALID'
            entry['expectedRejection'] = exc.code
        else:
            assert name == 'devourer' and not edited['changes']
            entry['graphValidated'] = True
            assert corrected['talents'] == actor['talents']
            target = root / 'evidence/devourer_engine_export_71586.json'
            target.write_text(json.dumps({'runtimeSource': commit, 'gameBuild': build,
                'method': 'Current MID2 with previous corrected talents, re-exported and checked against 71586 TraitEdge',
                'talents': actor['talents'], 'reportSha256': entry['reportSha256']}, indent=2) + '\n')
    if name == 'independent':
        assert actor['talents']
        assert json.loads(Path('tests/fixtures/simc/giannis_wcl_engine_export_71586.json').read_bytes())['talents'] == actor['talents']
        target = root / 'evidence/giannis_wcl_engine_export_71586.json'
        target.write_text(json.dumps({'runtimeSource': commit, 'gameBuild': build,
            'method': 'Independent cloud SimC export of entry/rank inputs', 'talents': actor['talents'],
            'reportSha256': entry['reportSha256']}, indent=2) + '\n')
    print(json.dumps(entry), flush=True)
    records.append(entry)
(root / 'evidence/simc-smoke.json').write_text(json.dumps(records, indent=2) + '\n')
