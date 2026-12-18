"""Read only the previous release's dedicated smoke builds and jobs via the current owner API."""
import hashlib
import base64
import json
import sys
import zlib
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[2]))
from accept_web import Web, PRIVATE, require, safe_json, short


def history(web, prior):
    folder = PRIVATE / prior / ('accept-' + web.target)
    saved = json.loads((folder / 'builds.json').read_bytes())
    result = {}
    for version, count in (('0_5', 2), ('1_0', 3)):
        entry = saved[version]
        prefix = '/poe2/builds/' + entry['id']
        build = web.api(prefix)
        require(build['gameVersion'] == version and len(build['summary']['weaponSetPoints']) == count,
                'historical summary mismatch')
        web.api(prefix, who='B', expected=(404,))
        job_path = '/poe2/jobs/' + entry['job']
        web.api(job_path, who='B', expected=(404,))
        job = web.api(job_path)
        require(job['status'] == 'succeeded', 'historical job unavailable')
        previous = job['result']
        xml = zlib.decompress(base64.urlsafe_b64decode(previous['exportCode']))
        require(hashlib.sha256(xml).hexdigest() == previous['outputSha256'], 'historical export modified')
        tree = web.api(prefix + '/tree?jobId=' + job['id'])
        require(tree['inputSha256'] == previous['outputSha256'] and tree['weaponSetCount'] == count
                and tree['engineVersion'] == build['engineVersion'], 'wrong historical tree')
        diff = web.api('/poe2/compare', {'jobIds':[entry['baseline'],entry['job']]})
        require(diff['metrics']['CombinedDPS']['candidate'] > 0, 'no historical effect')
        result[version] = {'priorJobHash': short(job['id']), 'weaponSets':count, 'treeMatchesExport':True,
                           'priorEndingRetained':xml.endswith(b'\n'), 'secondOwnerDenied':True}
    snapshot = json.loads((folder / 'smoke-snapshot.json').read_bytes())
    expected = json.loads((folder / 'simc.json').read_bytes())[1]
    owner = json.loads(web.fixture.read_bytes())['sessions']['A']['owner']
    with web.connect() as connection:
        job = connection.execute("""SELECT id FROM simc.simulation_jobs WHERE user_id=%s AND idempotency_key=%s
                                   AND status='succeeded'""",(owner, snapshot['multi'])).fetchone()[0]
    require(short(job) == expected['jobHash'], 'historical SimC job mismatch')
    path = '/simc/jobs/' + str(job)
    web.api(path, who='B', expected=(404,))
    existing = web.api(path + '?view=workbench&scenarioVersion=4&reportLocale=zhCN')
    require(existing['result']['metricValue'] == expected['metric'] > 0, 'historical SimC result changed')
    result['simc'] = {'priorJobHash':short(job), 'samePositiveMetric':True, 'secondOwnerDenied':True}
    safe_json(web.storage / ('previous.json' if prior=='v5' else 'original-v2.json'), result)
    print(web.target, prior, 'two builds, summaries, original export bytes, trees, comparisons, SimC and isolation verified')


if __name__ == '__main__':
    web = Web(*sys.argv[1:])
    for tag in ('v5', 'v2'):
        history(web, tag)
