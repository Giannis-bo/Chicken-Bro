"""End-to-end PoB acceptance. Only uses the two upstream-generated test inputs."""
import base64
import json
import sys
import time
import zlib
from uuid import uuid4
from xml.etree import ElementTree as ET

from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parents[2]))
from accept_web import Web, require, safe_json, short
from stage_release import ROOT


def source(version):
    folder = ROOT / 'work' / ('fixtures' if version == '1_0' else 'fixtures-legacy')
    xml = (folder / 'build-1.xml').read_text()
    node = json.loads((folder / 'build-1.json').read_text())['reachableNode']
    if version == '1_0':
        tree = ET.fromstring(xml)
        active = int(tree.find('Tree').get('activeSpec', '1'))
        spec = tree.findall('Tree/Spec')[active - 1]
        spec.set('nodes', ','.join(filter(None, [spec.get('nodes'), str(node)])))
        ET.SubElement(spec, 'WeaponSet3', nodes=str(node))
        xml = ET.tostring(tree, encoding='unicode')
    return base64.urlsafe_b64encode(zlib.compress(xml.encode())).decode(), node


def check(w):
    from server.app.poe2.engine import RELEASE_VERSION, LEGACY_VERSION, decode_build, active_tree_version
    state = w.storage / 'builds.json'
    rows = json.loads(state.read_bytes()) if state.exists() else {}
    result = []
    for tree, version, sets, title in (
            ('0_5', LEGACY_VERSION, 2, '复核 V6 0.5 旧构筑'),
            ('1_0', RELEASE_VERSION, 3, '复核 V6 1.0 三武器组')):
        encoded, node = source(tree)
        if tree not in rows:
            build = w.api('/poe2/builds', {'source': encoded, 'title': title})
            rows[tree] = {'id': build['id'], 'key': str(uuid4())}
            safe_json(state, rows)
        record = rows[tree]
        bid = record['id']
        prefix = '/poe2/builds/' + bid
        build = w.api(prefix)
        require(build['gameVersion'] == tree and build['engineVersion'] == version, 'incorrect engine')
        w.api(prefix, who='B', expected=(404,))
        w.api(prefix + '/tree', who='B', expected=(404,))
        w.api(prefix + '/export', who='B', expected=(404,))
        require(bid not in [r['id'] for r in w.api('/poe2/builds', who='B')['items']], 'foreign build listed')
        tree_view = w.api(prefix + '/tree')
        require(tree_view['treeVersion'] == tree and tree_view['weaponSetCount'] == sets and
                len(tree_view['nodes']) >= 1000 and tree_view['engineVersion'] == version, 'tree contract')
        if sets == 3:
            require(build['summary']['weaponSetPoints'] == [0, 0, 1] and
                    next(n for n in tree_view['nodes'] if n['id'] == node)['allocation'] == 3, 'set 3 lost')
        exported = decode_build(w.api(prefix + '/export')['exportCode'])
        require(len(build['summary']['weaponSetPoints']) == sets, 'wrong number of weapon sets')
        require(active_tree_version(exported) == tree, 'round trip lost tree')
        baseline = [r for r in w.api('/poe2/jobs?buildId=' + bid)['items'] if r['changes'] == {}]
        require(len(baseline) == 1 and baseline[0]['status'] == 'succeeded', 'import baseline')
        base = baseline[0]['id']
        body = {'buildId': bid, 'changes': {'skillGroups': [{'index': 1, 'gems': [
                {'name': 'Spark', 'level': 15, 'quality': 0}]}]}, 'idempotencyKey': record['key']}
        w.api('/poe2/jobs', body, who='B', expected=(404,))
        jid = w.api('/poe2/jobs', body)['id']
        require(w.api('/poe2/jobs', body)['id'] == jid, 'duplicate job')
        record.update({'job': jid, 'baseline': base, 'nodes': len(tree_view['nodes'])})
        safe_json(state, rows)
        job_path = '/poe2/jobs/' + jid
        w.api(job_path, who='B', expected=(404,))
        for _ in range(100):
            job = w.api(job_path)
            if job['status'] not in ('queued', 'running'):
                break
            time.sleep(1)
        require(job['status'] == 'succeeded', 'job failed ' + str(job.get('errorCode')))
        require(job['result']['engineVersion'] == version and job['result']['inputSha256'] == build['inputSha256'],
                'wrong provenance')
        changed = w.api(prefix + '/tree?jobId=' + jid)
        require(changed['engineVersion'] == version and changed['treeVersion'] == tree and
                changed['inputSha256'] == job['result']['outputSha256'], 'modified tree mismatch')
        require(job['result']['exportCode'] and active_tree_version(decode_build(job['result']['exportCode'])) == tree,
                'exported candidate mismatch')
        w.api('/poe2/compare', {'jobIds': [base, jid]}, who='B', expected=(404,))
        comparison = w.api('/poe2/compare', {'jobIds': [base, jid]})
        dps = comparison['metrics']['CombinedDPS']
        require(comparison['engineVersion'] == version and dps['baseline'] > 0 and dps['candidate'] > 0 and
                dps['delta'] != 0, 'non-effective skill change')
        result.append({'tree': tree, 'weaponSets': sets, 'engine': version, 'nodes': len(tree_view['nodes']),
                       'jobHash': short(jid), 'dps': dps, 'inputSha256': build['inputSha256']})
        print(json.dumps(result[-1]), flush=True)
    w.api('/poe2/compare', {'jobIds': [r['job'] for r in rows.values()]}, expected=(409,))
    w.api('/poe2/builds/' + rows['1_0']['id'] + '/tree?jobId=' + rows['0_5']['job'], expected=(404,))
    safe_json(w.storage / 'pob.json', result)
    print(w.target, 'versions pinned, export, idempotency, owner isolation and comparison validated')


if __name__ == '__main__':
    check(Web(*sys.argv[1:]))
