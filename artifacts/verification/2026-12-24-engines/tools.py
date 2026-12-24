"""Stage a flat, digest-bound tool bundle from the tracked release helpers."""
from pathlib import Path
import hashlib
import io
import sys
import tarfile

base = Path(__file__).resolve().parent
paths = {
    '2026-12-18-game-refresh': 'stage_release release_common activate_candidate activate_web stage_official accept_simc accept_web',
    '2026-12-18-game-review': 'review_guard review_history review_pob stage_review',
    '2026-12-21-architecture': 'accept_release recover_databases deploy',
    base.name: 'release',
}
files = {n+'.py':(base.parent/p/(n+'.py')).read_bytes() for p,names in paths.items() for n in names.split()}
browser = (base.parent/'2026-12-21-architecture/browser_release.cjs').read_bytes()
assert browser.count(b'12.1.7.71535') == 1
files['browser_release.cjs'] = browser.replace(b'12.1.7.71535', b'12.1.7.71586')
files['SHA256SUMS'] = ''.join(hashlib.sha256(data).hexdigest()+'  '+name+'\n' for name,data in files.items()).encode()
out = Path(sys.argv[1])
with tarfile.open(out, 'w') as tar:
    for name,data in files.items():
        meta=tarfile.TarInfo(name)
        meta.mode=0o600
        meta.size=len(data)
        tar.addfile(meta,io.BytesIO(data))
print(hashlib.sha256(out.read_bytes()).hexdigest())
