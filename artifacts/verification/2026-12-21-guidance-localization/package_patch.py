"""Package only the two runtime trees from a clean cloud checkout."""
import json
from pathlib import Path
import shutil
import sys

PRIOR = Path(__file__).resolve().parent.parent / '2026-12-21-architecture'
sys.path.insert(0, str(PRIOR))
from package_delivery import git, inventory, require, runtime_paths, sha, smoke

BASE_DIGEST = 'b98c825f666801c570c0b851477d1653e4dd629b2d447cb9712f295095bc7cff'
WEB_DELTA = {
    'server/app/simulation/localization.py', 'server/app/simulation/report.py',
    'server/app/simulation/phase_evidence.py',
    'server/app/simulation/data/localization/README.md',
    *(f'server/app/simulation/data/localization/{build}/{name}.json'
      for build in ('12.1.0.69299', '12.1.0.69814', '12.1.0.69933', '12.1.5.70391', '12.1.7.71535')
      for name in ('manifest', 'report-rules')),
}
QQ_DELTA = {'server/app/channels/qq_official/' + name for name in
            ('guidance.md', 'guidance.py', 'query_repository.py', 'query_service.py', 'runtime.py')}
SHARED = {'server/app/chickenbro/codex_adapter.py'}


def package(target):
    require(target.is_absolute() and target.resolve() == target and target.parent == Path.cwd().parent,
            'unexpected package destination')
    previous = PRIOR / 'delivery.json'
    require(sha(previous) == BASE_DIGEST and not git('status', '--porcelain', '--untracked-files=all'),
            'previous delivery changed or dirty source')
    base = json.loads(previous.read_bytes())
    commit = git('rev-parse', 'HEAD')
    for folder in ('apps', 'packages', 'package.json', 'package-lock.json'):
        require(not git('diff', '--name-only', base['sourceCommit'], 'HEAD', '--', folder), 'H5 inputs changed')
    target.mkdir(mode=0o700)
    delivery = {'sourceCommit': commit, 'parentDelivery': BASE_DIGEST}
    files = set(git('ls-files', '-z').strip('\0').split('\0'))
    for key, delta in (('web', WEB_DELTA), ('qqbot', QQ_DELTA)):
        folder = target / key
        expected = {}
        for name in runtime_paths(key, files):
            src = Path.cwd() / name
            require(src.resolve() == src and src.is_file(), 'unexpected runtime path')
            dst = folder / name
            dst.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            expected[name] = sha(src)
        changed = {name for name, digest in expected.items() if base[key].get(name) != digest}
        require(set(base[key]) <= expected.keys() and changed == delta | SHARED,
                'runtime delta mismatch: ' + str(changed ^ (delta | SHARED)))
        smoke(folder, key)
        require(inventory(folder) == expected, 'runtime identity changed')
        delivery[key] = expected
        print(key, len(expected), 'paths,', len(changed), 'changed')
    for name in ('production', 'candidate'):
        delivery[name] = base[name]
    require(not git('status', '--porcelain', '--untracked-files=all') and git('rev-parse', 'HEAD') == commit,
            'checkout changed during package')
    manifest = target / 'delivery.json'
    manifest.write_text(json.dumps(delivery, indent=2, sort_keys=True) + '\n')
    print('delivery', sha(manifest), commit)


if __name__ == '__main__':
    package(Path(sys.argv[1]))
