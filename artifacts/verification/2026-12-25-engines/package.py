"""Package only the verified Web runtime and the separately built sites on wow-lighthouse."""
import json
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path('artifacts/verification/2026-12-21-architecture').resolve()))
from runtime_files import runtime_files
from package_delivery import git, inventory, sha, smoke, require

root = Path.cwd().parent
base_pin = 'ab90b0a00c5eb16f16e364fd17bd0844ecbf11933229791f0dc3700984477593'
base = Path('artifacts/verification/2026-12-24-engines/delivery.json')
require(sha(base) == base_pin and not git('status', '--porcelain', '--', 'apps', 'packages', 'server', 'scripts', 'tests'), 'dirty tree')
prior = json.loads(base.read_bytes())
commit = git('rev-parse', 'HEAD')
out = root / ('package-' + commit[:12])
out.mkdir(mode=0o700)
old = prior['web']
delta = {'server/poe2_candidate_runtime.py','server/app/poe2/engine.py','server/app/simulation/localization.py'}
delta |= {'server/app/simulation/data/' + s + '-12.1.0.json' for s in ('item-variants','traits','trait-labels','trait-paths')}
web = out / 'web'
for name in sorted(old):
    src = Path(name)
    require(src.is_file() and not src.is_symlink() and git('ls-files', '--', name) == name, 'source file missing')
    dest = web / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)
runtime = inventory(web)
require({k for k,v in runtime.items() if old.get(k) != v} == delta, 'unexpected runtime delta')
smoke(web, 'web')
delivery = dict(web=runtime, sourceCommit=commit, parentDelivery=base_pin)
for target in ('candidate','production'):
    src = Path('apps/mini-taro/dist') / (target + '-e2')
    hashes = {k.removeprefix('./'):v for v,k in (r.split('  ',1) for r in
              (root/'evidence'/('web-'+target+'-e2.sha256')).read_text().splitlines())}
    require(inventory(src) == hashes and 'index.html' in hashes, 'build changed')
    for rev in ('3d6df1a6','7d6f530c','fe64d19f','e149e23a'):
        prefix = 'poe2-tree-art/' + rev + '/'
        manifest = json.loads((src/prefix/'manifest.json').read_bytes())
        require(manifest['engineCommit'].startswith(rev) and len(manifest['icons']) > 500, 'art mismatch')
        if rev != 'e149e23a':
            require(all(v == prior[target][k] for k,v in hashes.items() if k.startswith(prefix)), 'old art drift')
    shutil.copytree(src, out/target)
    delivery[target] = hashes
simc = root/'work/runtime-simc'
delivery['simc'] = inventory(simc)
require(delivery['simc']['simc'] == (simc/'binary.sha256').read_text().strip(), 'simc hash changed')
require(set(delivery['simc']) == {'simc','.commit','binary.sha256','source-archive.sha256','built-at'},'invalid engine')
pob = Path('/opt/chickenbro-poe2-runtime/e149e23a')
require(inventory(pob/'pob') == inventory(root/'tooling/pob'), 'pob source changed')
delivery['pob'] = inventory(pob/'pob')
delivery['pobRoot'] = runtime_files(pob/'root')
require(inventory(Path('/opt/chickenbro-poe2-runtime/fe64d19f/pob')) == prior['pob'], 'prior PoB drift')
shutil.copyfile(base, out/'previous.json')
manifest = out/'delivery.json'
manifest.write_text(json.dumps(delivery, indent=2, sort_keys=True)+'\n')
print(commit, len(runtime), sha(manifest), out)
