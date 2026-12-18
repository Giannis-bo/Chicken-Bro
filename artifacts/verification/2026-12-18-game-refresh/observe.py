"""Measure the serving release, including a fixed 60-second minimum gate and error readback."""
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from activate_web import PROD, PAIRS, UNITS, idle, verify
from accept_web import HOST, LoopbackTLS, safe_json
from release_common import PRIVATE, manifest, pid, require, show
from stage_official import ready_official
from activate_candidate import verify as candidate_verify


def service_errors(since):
    args = ['journalctl', '--quiet', '--no-pager', '--since', '@' + str(int(since)), '-o', 'json']
    for unit in PAIRS[PROD]:
        args.extend(['--unit', unit + '.service'])
    raw = subprocess.check_output(args)
    count = 0
    for line in raw.splitlines():
        entry = json.loads(line)
        text = str(entry.get('MESSAGE') or '')
        if int(entry.get('PRIORITY', 7)) <= 3 or re.search(
                r'(?:^|\s)(?:ERROR|CRITICAL):|Traceback \(most recent call last\)|HTTP/[\d.]+" 5\d\d', text):
            count += 1
    return count


def observe(tag, release_pin, mode):
    m = manifest(tag, release_pin)
    folder = PRIVATE / tag / 'web-release-r2'
    activated = json.loads((folder / 'activation.json').read_bytes())
    require(mode in ('window', 'final'), 'invalid probe mode')
    require(activated['release'] == m['overlaySha256'], 'wrong overlay')
    data = {'release': activated['release'], 'samples': [], 'activation': activated['after']}
    start = time.monotonic()
    for i in range(11 if mode == 'window' else 1):
        time.sleep(max(0, start + i * 6.1 - time.monotonic()))
        begin = time.monotonic()
        client = LoopbackTLS(HOST, timeout=5)
        client.request('GET', '/api/v2/health/readiness')
        response = client.getresponse()
        result = json.loads(response.read())
        client.close()
        elapsed = time.monotonic() - begin
        sample = {'status': result['status'], 'seconds': round(elapsed, 4), 'at': time.time(),
                  'allReady': all(v['status'] == 'ready' for v in result['components'].values())}
        data['samples'].append(sample)
        require(response.status == 200 and elapsed < 5 and sample['status'] == 'ready' and sample['allReady'],
                'readiness outside observation limits')
    data['duration'] = round(time.monotonic() - start, 3)
    data['maxSeconds'] = max(sample['seconds'] for sample in data['samples'])
    data['errors'] = service_errors(activated['before'])
    data['queuesEmpty'] = all(idle(db) for db in PAIRS)
    data['sameProcesses'] = all(pid(u) == activated['pids'][u] and show(u, 'NRestarts') == activated['starts'][u]
                                for u in UNITS)
    verify(m, True)
    candidate_verify(m)
    ready_official(time.time() - 22)
    path = folder / (mode + '-' + str(int(time.time())) + '.json')
    safe_json(path, data)
    print(json.dumps({**data, 'samples': len(data['samples'])}))
    require(not data['errors'] and data['queuesEmpty'] and data['sameProcesses'] and
            (mode == 'final' or data['duration'] >= 60), 'observation failed')


if __name__ == '__main__':
    observe(*sys.argv[1:])
