"""Package only the two runtime trees from a clean cloud checkout."""
import json
from pathlib import Path
import shutil
import sys

PRIOR = Path(__file__).resolve().parent.parent / '2026-12-21-architecture'
sys.path.insert(0, str(PRIOR))
from package_delivery import git, inventory, require, runtime_paths, sha, smoke

BASE_DIGEST = '8ae8eb63a653bfd407f3c436b4d18835139aa7519a9770e5d4dba548046a0035'
PARENT = PRIOR.parent / '2026-12-21-guidance-localization'
SHARED = {'server/app/platform/config.py'}
WEB_DELTA = {'server/poe2_candidate_runtime.py'}
RETIRED = {'server/test_login_runtime.py'}


def package(target):
    require(target.is_absolute() and target.resolve() == target and target.parent == Path.cwd().parent,
            'unexpected package destination')
    previous = PARENT / 'delivery.json'
    require(sha(previous) == BASE_DIGEST and not git('status', '--porcelain', '--untracked-files=all'),
            'previous delivery changed or dirty source')
    base = json.loads(previous.read_bytes())
    commit = git('rev-parse', 'HEAD')
    for folder in ('apps', 'packages', 'package.json', 'package-lock.json'):
        require(not git('diff', '--name-only', base['sourceCommit'], 'HEAD', '--', folder), 'H5 inputs changed')
    target.mkdir(mode=0o700)
    delivery = {'sourceCommit': commit, 'parentDelivery': BASE_DIGEST}
    files = set(git('ls-files', '-z').strip('\0').split('\0'))
    for key, delta in (('web', WEB_DELTA), ('qqbot', set())):
        folder = target / key
        expected = {}
        removed = RETIRED if key == 'web' else set()
        for name in sorted(set(runtime_paths(key, files)) - removed):
            src = Path.cwd() / name
            require(src.resolve() == src and src.is_file(), 'unexpected runtime path')
            dst = folder / name
            dst.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            expected[name] = sha(src)
        changed = {name for name, digest in expected.items() if base[key].get(name) != digest}
        require(set(base[key]) - expected.keys() == removed and changed == delta | SHARED,
                'runtime delta mismatch: ' + str(changed ^ (delta | SHARED)))
        if key == 'web':
            require(not (folder / 'server/test_login_runtime.py').exists(), 'retired public launcher in release')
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
