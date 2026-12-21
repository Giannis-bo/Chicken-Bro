"""Build an official-only update from an exact checkout. Only the two unit templates may change."""
import json
from pathlib import Path
import shutil
import sys

PARENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PARENT.parent / '2026-12-21-architecture'))
from package_delivery import git, inventory, require, runtime_paths, sha, smoke

PARENT_PIN = '456a9464bce445b623637995c884bf3b145b82ddfdc5a4b0dd98b07c4a262125'
UNITS = {'server/qq-official/chickenbro-qq-official' + role + '.service' for role in ('', '-worker')}


def package(dest):
    require(dest.is_absolute() and dest.resolve() == dest and dest.parent == Path.cwd().parent,
            'unexpected package directory')
    require(not git('status', '--porcelain', '--untracked-files=all'), 'dirty checkout')
    commit = git('rev-parse', 'HEAD')
    source = PARENT / 'delivery.json'
    require(sha(source) == PARENT_PIN, 'previous package changed')
    parent = json.loads(source.read_bytes())
    files = set(git('ls-files', '-z').strip('\0').split('\0'))
    paths = runtime_paths('qqbot', files)
    require(set(paths) == set(parent['qqbot']), 'runtime inventory changed')
    require(not git('diff', '--name-only', parent['sourceCommit'], 'HEAD', '--', 'server/app', 'apps',
                    'packages', 'package.json', 'package-lock.json'), 'unexpected application change')
    dest.mkdir(mode=0o700)
    folder = dest / 'qqbot'
    for name in paths:
        source = Path.cwd() / name
        require(source.resolve() == source and source.is_file(), 'unexpected runtime path')
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, folder / name)
    smoke(folder, 'qqbot')
    actual = inventory(folder)
    changed = {name for name in paths if actual[name] != parent['qqbot'][name]}
    require(set(actual) == set(paths) and changed == UNITS, 'unexpected release changes')
    require(git('rev-parse', 'HEAD') == commit and not git('status', '--porcelain', '--untracked-files=all'),
            'checkout changed during package')
    manifest = dest / 'delivery.json'
    manifest.write_text(json.dumps(dict(qqbot=actual, sourceCommit=commit, parentDelivery=PARENT_PIN),
                                   sort_keys=True, indent=2) + '\n')
    print('official package', len(actual), 'files', len(changed), 'unit changes', sha(manifest), commit)


if __name__ == '__main__':
    package(Path(sys.argv[1]))
