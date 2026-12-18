"""Preserve the exact, separately running official bot release. Overlay only its Codex adapter."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import time

from release_common import PRIVATE, REVISION, atomic, database, digest, inventory, manifest, process, query, require

SOURCE = Path('/opt/chickenbro-qq-official-candidate-20261014')
NEXT = Path('/opt/chickenbro-qq-official-releases/refresh-20261218')
RECORD = PRIVATE / 'official'
CHANNEL = Path('/etc/chickenbro-qq-official/channel.json')
CHANNEL_SHA = 'ab69f47c61500864120d6529e72a974f88558986bf7c44d667011307b00c59e6'
SOURCE_SHA = 'd14ceb57d687a9870de5bf4b26d3941ebf24417825b5726f5e85bd8a8aac2940'
UNITS = ('chickenbro-qq-official', 'chickenbro-qq-official-worker')
DB = 'chickenbro_qq_official_candidate'
RESTORE = 'chickenbro_qq_official_restore_20261218'
HEALTH = Path('/var/lib/chickenbro/qq-official/channel-health.json')
ADAPTER = 'server/app/chickenbro/codex_adapter.py'
STDIO = 'server/app/chickenbro/codex_stdio.py'


def identity(records):
    return hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest()


def check_channel():
    require(digest(CHANNEL) == CHANNEL_SHA, 'group binding drift')
    config = json.loads(CHANNEL.read_bytes())
    groups = config['approvedGroupBindings']
    require(config['enabled'] and set(groups) == {'1127827451', '699343722'}
            and len(config['allowedGroupOpenIds']) == 2 and len(set(groups.values())) == 2
            and set(groups.values()) == set(config['allowedGroupOpenIds']), 'group mismatch')
    require(query(DB, 'select count(*) from qq_channel.official_group_revocations') == '0', 'revocation detected')


def ready_official(since, revision=REVISION, timeout=80):
    end = time.monotonic() + timeout
    check_channel()
    while time.monotonic() < end:
        info = json.loads(HEALTH.read_bytes())
        if (info.get('gatewayReady') is True and info['observedAt'] > since and
                0 <= time.time() - info['observedAt'] < 25 and info['runtimeRevision'] == revision):
            require(info['allowedGroupCount'] == 2 and info['queryOnly'] is True and
                    info['guidanceModelEnabled'] is True and info['guidanceToolAccess'] is False, 'policy mismatch')
            return
        time.sleep(2)
    raise RuntimeError('official gateway did not confirm readiness')


def stage(tag, pin):
    os.umask(0o022)
    release = manifest(tag, pin)
    check_channel()
    for unit in UNITS:
        cwd, env = process(unit)
        require(cwd == SOURCE and database(env) == DB and env['WOW_WORKER_V2_SCOPE'] == 'qq_official',
                'wrong official service')
    records = inventory(SOURCE)
    require(identity(records) == SOURCE_SHA and not NEXT.exists(), 'unexpected official release')
    RECORD.mkdir(mode=0o700)
    ignore = shutil.ignore_patterns('__pycache__', '*.pyc')
    shutil.copytree(SOURCE, RECORD / 'previous', ignore=ignore)
    require(records == inventory(RECORD / 'previous'), 'private copy failed')
    NEXT.parent.mkdir(exist_ok=True)
    shutil.copytree(RECORD / 'previous', NEXT)
    adapter = NEXT / ADAPTER
    original = adapter.read_bytes()
    field = b"config['model_reasoning_effort'] = 'low'"
    require(original.count(field) == 1, 'unexpected adapter')
    atomic(adapter, original.replace(field, b"config.setdefault('model_reasoning_effort', 'low')"), 0o644)
    require(records[STDIO] == release['baseFiles'][STDIO], 'stdio source drift')
    atomic(NEXT / STDIO, (Path(release['backend']) / STDIO).read_bytes(), 0o644)
    after = inventory(NEXT)
    require(records.keys() == after.keys() and {k for k in records if records[k] != after[k]} == {STDIO, ADAPTER}
            and after[STDIO] == release['runtime'][STDIO], 'unintended official changes')
    report = {'before': records, 'after': after, 'channel': CHANNEL_SHA,
              'beforeSha': SOURCE_SHA, 'afterSha': identity(after)}
    atomic(RECORD / 'manifest.json', json.dumps(report, sort_keys=True).encode())
    print('official private backup and stage', len(after), report['afterSha'], digest(RECORD / 'manifest.json'))


if __name__ == '__main__':
    stage(*sys.argv[1:])
