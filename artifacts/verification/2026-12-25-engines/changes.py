"""Additional smoke for class modules touched by the engine update. Cloud, synthetic profiles only."""
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys
sys.path.insert(0, str(Path.cwd()))
from server.app.simulation.report import normalize_simc_report
from server.app.simulation.localization import catalog_for_build, localize_report
from server.app.simulation.report_identity import npc_sources_from_html

root = Path.cwd().parent
commit = '3071974863886fe9e79f88f6c6b2dad9f69034e3'
exe = Path('/opt/wow-simc/releases') / commit / 'simc'
sha = hashlib.file_digest(exe.open('rb'), 'sha256').hexdigest()
assert sha == (exe.parent/'binary.sha256').read_text().strip()
records = []
for label in ('Evoker_Devastation', 'Evoker_Augmentation', 'Priest_Shadow', 'Monk_Windwalker'):
    aug = label == 'Evoker_Augmentation'
    tier = 'MID1' if label.startswith('Evoker') else 'MID2'
    case = 'Evoker_Devastation' if aug else label
    p = root / 'tooling/simc/profiles' / tier / f'{tier}_{case}.simc'
    profile = p.read_text()
    if aug:
        profile = re.sub(r'(?m)^(?:actions[^=\n]*|talents|class_talents|hero_talents|spec_talents|omnium_talents)=.*$', '', profile)
        profile = profile.replace('spec=devastation', 'spec=augmentation') + '\nload_default_talents=1\n'
        label='Evoker_Augmentation'
    name = re.search(r'(?m)^(?:evoker|priest|monk)="([^"]+)"',profile)[1]
    for targets in (1,5):
        dst = root/'work'/f'{label}-{targets}'
        raw, html = dst.with_suffix('.json'),dst.with_suffix('.html')
        args=[str(exe),'-','iterations=100','max_time=60','seed=71586','threads=1','item_db_source=local',
              f'desired_targets={targets}',f'json={raw},full_states=0',f'html={html}','report_details=1']
        with dst.with_suffix('.log').open('w') as log:
            subprocess.run(args,cwd=dst.parent,input=profile,text=True,stdout=log,stderr=log,timeout=80,check=True)
        identity={}
        report=normalize_simc_report(raw.read_bytes(),expected_actor=name,identity_sink=identity,
                                     npc_sources=npc_sources_from_html(html.read_text()))
        build = report['engine']['gameVersion']
        assert build == '12.1.7.71586' and math.isfinite(report['metric']['value']) and report['metric']['value'] > 0
        if aug:
            assert report['actor']['specialization']=='Augmentation'
        loc = localize_report(report,identity,catalog_for_build(build),engine_revision=f'simc:managed:{commit}:{sha}')
        assert loc['status'] in ('complete','partial')
        records.append(dict(case=label,targets=targets,metric=report['metric']['value'],locale=loc['status'],
                            reportSha256=hashlib.sha256(raw.read_bytes()).hexdigest()))
        print(label,targets,records[-1]['metric'],loc['status'],flush=True)
(root/'evidence/changes.json').write_text(json.dumps(records,indent=2)+'\n')
