"""Four overlapping, read-only requests for distinct synthetic builds, after both were saved."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import time

sys.path.append(str(Path(__file__).resolve().parents[2]))
from accept_web import Web, require, safe_json


def check(web):
    require(web.target == 'candidate', 'isolated concurrency test only')
    originals = json.loads((web.storage / 'builds.json').read_bytes())
    primary_id = originals['1_0']['id']
    alternate = next(b for b in web.api('/poe2/builds')['items'] if b['title']=='复核 V6 候选回读 85')
    primary = web.api('/poe2/builds/' + primary_id)
    require(primary['inputSha256'] != alternate['inputSha256'], 'different inputs required')
    for build in (primary,alternate):
        web.api('/poe2/builds/' + build['id'] + '/tree', who='B', expected=(404,))

    def fetch(index):
        build = (primary,alternate)[index%2]
        start = time.monotonic()
        tree = web.api('/poe2/builds/' + build['id'] + '/tree',expected=(200,503))
        seconds = round(time.monotonic()-start,3)
        if 'error' in tree:
            return {'code':tree['error']['code'],'seconds':seconds}
        require(tree['buildId']==build['id'] and tree['inputSha256']==build['inputSha256'] and
                tree['treeVersion']=='1_0' and len(tree['nodes'])==originals['1_0']['nodes'], 'wrong source')
        return {'level':build['summary']['level'], 'seconds':seconds, 'code':'OK', 'nodes':len(tree['nodes'])}

    with ThreadPoolExecutor(max_workers=4) as pool:
        result = list(pool.map(fetch,range(4)))
    print(result)
    require(all(r['code']=='OK' and r['seconds']<65 for r in result), 'concurrency check failed')
    safe_json(web.storage/'overlap.json',result)


if __name__=='__main__':
    check(Web(*sys.argv[1:]))
