"""Read-only, release-specific live and recovery checks after retirement."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tomllib

private=Path('/var/lib/chickenbro-refresh-20261218')
review=private/'review-tree-0902'
pins={
    "stage_release.py": "b14bc05c965a62028ce0833cd139f4a575e9a119a4c1403e90c891c1c8abed6c",
    "release_common.py": "560499d21172276693fede74f506a3b46ea1525d6e08728c758523a1f54fb78a",
    "activate_web.py": "45db23414d8fed56ea7536e1e15c5f5cd4620d0de89fd077157e8d6f74c1cc51",
    "activate_candidate.py": "d7b2e4ea7ffc2194dbc8a71fa8296e39d6247487b05b0677c0441ba458753a8e",
    "stage_official.py": "b156307cc89e6ffb6ec045dd8ccf30aa0fffdb9e5e8bc5b7ab35f2c022b67e4e",
    "backup_official.py": "423f1e77e2f9415ad54dc0d3577a45f3df097fd4c68255f5c0ac630c354b2142",
    "activate_official.py": "062bbf5a4e136f4cc25630cd1525ce7a30267838c5e344a897ea75440fad84ee",
    "review-tree-0902/stage_review.py": "a03be3c5679398a4ccfcabaecb5b24c7ed7567ec71558eddfbdc7a300c89a881",
    "review-tree-0902/review_guard.py": "e44af0cdc4ba8587bd780201e05455298a952b3383483538ddee743e55bc76d2",
    "review-tree-0902/activate_review.py": "8041502b61c5eae1cefceab0c00ca1be55d33d86abbd5adaf528e2d7f57a71f0",
    "review-tree-0902/operator-v6/run_review.sh": "88dfa03aafe8b1ef1ef1ba3b91fe026428eb0af319c434123f6642920d95640a",
    "v6/release.json": "93cae3d3ac5ae424eccb198b8fc4e42e2d092d31bf4e34bcf6953a5bb7e71e98"
}
for name,expected in pins.items():
    path=private/name
    if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
        raise RuntimeError('unexpected release artifact '+name)
sys.path[:0]=[str(review),str(private)]
import activate_review as app
import activate_official as bot
from release_common import CLI, CODEX_HOME, REVISION, inventory, manifest, process, require
from review_guard import locks

with locks():
    deployment=manifest('v6','26d73c62702a208dcd9a9cbcb21355b0c6cbe352dcd41412749ab15a43f201cf')
    require(deployment['backend']=='/opt/chickenbro-releases/review-20261218-baa9feeb576e7cf2','wrong release')
    bot.main('verify','9283743591adb0c36a190c10b3986bf2dce38893bca7e39fea9f081441eb1d07')
    for target in ('production','candidate'):
        app.verify(deployment,target,isolated=True)
        require(inventory(Path(deployment[target]))==deployment[target+'Files'],'web content drift')
        print(target,'matched',len(deployment[target+'Files']),'files')
    for name in (*app.web.PAIRS[app.web.PROD],*app.candidate.UNITS,*bot.UNITS):
        _,e=process(name)
        config=tomllib.loads((CODEX_HOME/(e['WOW_CODEX_PROFILE']+'.config.toml')).read_text())
        require(config['model']=='gpt-6.3-astra' and config['model_reasoning_effort']=='xhigh'
                and e['WOW_CODEX_RUNTIME_REVISION']==REVISION and Path(e['WOW_CODEX_BIN']).resolve()==CLI/'bin/codex',
                'model drift: '+name)
    print(len(deployment['runtime']),'runtime files and 6 active model profiles verified')
    for unit in ('chickenbro-test-api','chickenbro-test-worker','chickenbro-qq-candidate-api','chickenbro-qq-candidate-worker'):
        require(app.show(unit,'LoadState')=='masked' and app.show(unit,'ActiveState')=='inactive','retired process active')
for site in ('production','candidate'):
    subprocess.run(['/bin/bash',str(review/'operator-v6/run_review.sh'),'check-recovery',site],check=True)
