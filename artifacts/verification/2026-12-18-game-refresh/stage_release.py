"""Stage only the audited overlay and two separately hashed H5 builds, retaining the live base."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys

ROOT = Path('/opt/chickenbro-candidates/refresh-20261218')
PRIVATE = Path('/var/lib/chickenbro-refresh-20261218')
BASE = Path('/opt/chickenbro-releases/simc-characters-20261016-fc393359efea1d13')
OLD_WEB = Path('/var/www/chickenbro-web/releases/changelog-36a11c405d95d2854861ff78209b227d15822908')
SOURCE = ROOT / 'source'
EVIDENCE = SOURCE / 'artifacts/verification/2026-12-18-game-refresh'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(p):
    with p.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def index(p, expected):
    raw = p.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == expected, 'unexpected file list')
    result = {}
    for line in raw.decode().splitlines():
        sha, name = line.split('  ', 1)
        key = Path(name)
        require(re.fullmatch('[a-f0-9]{64}', sha) and not key.is_absolute() and '..' not in key.parts
                and str(key) not in result, 'unsafe path')
        result[str(key)] = sha
    return result


def inventory(p, runtime=False):
    records = {}
    for item in sorted(p.rglob('*')):
        if '__pycache__' in item.parts or item.suffix == '.pyc':
            continue
        require(not item.is_symlink(), 'unexpected symlink')
        if item.is_file():
            name = str(item.relative_to(p))
            if not runtime or name.startswith(('server/', 'packages/domain/src/poe2-terms')):
                records[name] = digest(item)
    return records


def stage(tag, overlay, candidate, production):
    require(re.fullmatch('v[1-9][0-9]*', tag), 'invalid stage')
    require(Path('/opt/chickenbro').resolve() == BASE and Path('/var/www/chickenbro-web/current').resolve() == OLD_WEB,
            'concurrent change')
    private = PRIVATE / tag
    private.mkdir(mode=0o700, parents=True, exist_ok=False)
    files = index(EVIDENCE / f'overlay-{tag}.sha256', overlay)
    require(all(f.startswith(('server/', 'scripts/', 'packages/domain/', 'apps/mini-taro/', 'tests/'))
                and 'qq_official' not in f and 'qq-official' not in f and 'app_qq_' not in f for f in files),
            'disallowed overlay')
    identity = 'refresh-20261218-' + overlay[:16]
    backend = BASE.parent / identity
    manifest = {'tag': tag, 'base': str(BASE), 'oldWeb': str(OLD_WEB), 'backend': str(backend),
                'baseFiles': inventory(BASE, True), 'oldWebFiles': inventory(OLD_WEB), 'overlay': files,
                'overlaySha256': overlay, 'baseGit': '36a11c405d95d2854861ff78209b227d15822908'}
    require(not backend.exists(), 'backend already exists')
    shutil.copytree(BASE, backend, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    for name, sha in files.items():
        dst = backend / name
        require((SOURCE / name).resolve() == SOURCE / name and digest(SOURCE / name) == sha, 'source changed')
        dst.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(SOURCE / name, dst)
        dst.chmod(0o644)
        require(digest(dst) == sha, 'copy mismatch')
    for folder, directories, _ in os.walk(backend):
        for sub in directories:
            (Path(folder) / sub).chmod(0o755)
    backend.chmod(0o755)
    runtime = inventory(backend, True)
    expected_runtime = {**manifest['baseFiles'], **{k: v for k, v in files.items()
                         if k.startswith(('server/', 'packages/domain/src/poe2-terms'))}}
    require(runtime == expected_runtime, 'runtime mismatch')
    manifest['runtime'] = runtime
    for env, pinned in [('candidate', candidate), ('production', production)]:
        src = SOURCE / 'apps/mini-taro/dist' / f'{env}-{tag}'
        expected = index(ROOT / 'evidence' / f'web-{env}-{tag}.sha256', pinned)
        require(expected == inventory(src), 'web build changed')
        dest = OLD_WEB.parent / (identity + '-' + env)
        require(not dest.exists(), 'web destination exists')
        dest.mkdir(mode=0o755)
        for name in expected:
            output = dest / name
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src / name, output)
            output.chmod(0o644)
        require(inventory(dest) == expected and len(expected) >= 18, 'web copy mismatch')
        manifest[env] = str(dest)
        manifest[env + 'Files'] = expected
    record = private / 'manifest.json'
    record.write_text(json.dumps(manifest, sort_keys=True, indent=2) + '\n')
    print(json.dumps({'backend': str(backend), 'overlay': len(files), 'runtime': len(runtime),
                      'candidate': len(manifest['candidateFiles']), 'production': len(manifest['productionFiles']),
                      'manifest': digest(record)}))


if __name__ == '__main__':
    os.umask(0o022)
    PRIVATE.mkdir(mode=0o700, exist_ok=True)
    stage(*sys.argv[1:])
