"""Prepare an exact delta over the verified Web application, without touching active services."""
import json
import os
from pathlib import Path
import re
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import activate_candidate as candidate
import activate_web as web
from release_common import PRIVATE, digest, inventory, manifest, require, show
from review_guard import locks
from stage_release import ROOT, index

BASELINE = '2e20b0a8fc4eab90fcde3c0030babf9d7e52cf67161984426959efc98d005836'
PARENT = 'e15f8c2df399edbfdf7b5450a52cd57d60ccd6a8007fda761f74f354dc41df22'
WORK = ROOT / 'review-0802'
SRC = WORK / 'source'
EVIDENCE = SRC / 'artifacts/verification/2026-12-18-game-review'


def environment(unit):
    # Bind path, optionality, load order and contents in the private manifest only.
    rows = []
    for raw in show(unit, 'EnvironmentFiles').splitlines():
        row = re.fullmatch(r'(/[A-Za-z0-9._/-]+) \(ignore_errors=(yes|no)\)', raw)
        require(row is not None, 'unrecognized environment entry')
        path = Path(row[1])
        require(not path.is_symlink() and (path.is_file() or (row[2]=='yes' and not path.exists())),
                'unexpected environment file presence')
        rows.append([str(path), row[2], digest(path) if path.exists() else None])
    require(rows, 'empty service environment')
    return rows


def bindings(target):
    is_candidate = target == 'candidate'
    units = candidate.UNITS if is_candidate else web.PAIRS[web.PROD]
    files = [candidate.PROFILE if is_candidate else web.PROFILES[0], web.REV_ENV,
             Path(web.POE['POE2_LUAJIT']), Path(web.ARCHIVE + '/root/usr/bin/luajit'),
             *(Path(root) / 'pob/src/HeadlessWrapper.lua' for root in (web.POB, web.ARCHIVE))]
    if is_candidate:
        files.append(Path('/opt/wow-simc/candidate-20261218/simc'))
    else:
        files.extend([web.POE_ENV, web.SIMC / 'simc', web.MARKER, Path('/usr/local/bin/codex')])
    records = {str(path): digest(path) for path in files}
    for unit in units:
        records['env:' + unit] = environment(unit)
        files = [show(unit, 'FragmentPath'), *show(unit, 'DropInPaths').split()]
        for path in files:
            if path != str(web.dropin(unit)):
                records[path] = digest(Path(path))
    return records


def copy_file(src, dst, expected):
    require(src.resolve() == src and digest(src) == expected, 'source identity changed')
    dst.parent.mkdir(exist_ok=True, parents=True)
    require(not dst.is_symlink(), 'unexpected destination symlink')
    shutil.copyfile(src, dst)
    dst.chmod(0o644)
    require(digest(dst) == expected, 'copy failed')


def stage(tag, overlay, h5_candidate, h5_production):
    require(re.fullmatch(r'v[3-9][0-9]*', tag), 'invalid delivery')
    parent = manifest('v5', PARENT)
    web.check_packages(manifest('v2', BASELINE))
    require(parent['parentManifest'] == BASELINE and h5_candidate == parent['candidatePin']
            and h5_production == parent['productionPin'], 'unrelated client or parent')
    web.verify(parent, True)
    candidate.verify(parent)
    prior = Path(parent['backend'])
    files = index(EVIDENCE / f'overlay-{tag}.sha256', overlay)
    require(set(files) == {'server/app/poe2/application.py','server/app/poe2/engine.py',
                           'tests/app_poe2_engine_test.py','tests/app_poe2_tree_test.py'}, 'out of scope')
    identity = 'review-20261218-' + overlay[:16]
    root = PRIVATE / tag
    dest = prior.parent / identity
    require(not dest.exists() and not root.exists(), 'delivery already exists')
    root.mkdir(mode=0o700)
    shutil.copytree(prior, dest, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    for name, sha in files.items():
        copy_file(SRC / name, dest / name, sha)
    runtime = inventory(dest, True)
    expected = {**parent['runtime'], **{k: v for k, v in files.items()
                if k.startswith(('server/', 'packages/domain/src/poe2-terms'))}}
    require(runtime == expected, 'backend identity changed')
    record = {'tag': tag, 'baseGit': parent['baseGit'], 'base': str(prior), 'parentManifest': PARENT,
              'backend': str(dest), 'runtime': runtime, 'overlay': files, 'overlaySha256': overlay,
              'serviceFiles': web.service_files(), 'bindings': {
                  target: bindings(target) for target in ('candidate','production')}, 'oldWeb': parent['production'],
              'profiles': {str(p): digest(p) for p in [*web.PROFILES, candidate.PROFILE]},
              'executors': {p.name: digest(p) for p in Path(__file__).parent.glob('*.py')}}
    for target, sha in [('candidate', h5_candidate), ('production', h5_production)]:
        source = SRC / 'apps/mini-taro/dist' / f'{target}-{tag}'
        targets = index(WORK / 'evidence' / f'web-{target}-{tag}.sha256', sha)
        require(targets == inventory(source) and 'index.html' in targets and
                len([x for x in targets if x.startswith('poe2-tree-art/')]) >= 4, 'H5 identity changed')
        out = Path(parent[target]).parent / (identity + '-' + target)
        out.mkdir(mode=0o755)
        for name, checksum in targets.items():
            copy_file(source / name, out / name, checksum)
        require(inventory(out) == targets, 'invalid H5 copy')
        record[target], record[target+'Files'], record[target+'Pin'] = str(out), targets, sha
    path = root / 'manifest.json'
    path.write_text(json.dumps(record, sort_keys=True, indent=2)+'\n')
    print(json.dumps({'manifest': digest(path), 'backend': str(dest), 'files': len(runtime),
                      'overlay': len(files), 'servicesUnchanged': True}))


if __name__ == '__main__':
    os.umask(0o022)
    with locks():
        stage(*sys.argv[1:])
