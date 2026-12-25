import sys,json,os
from pathlib import Path
sys.path.insert(0,str(Path.cwd()))
from server.app.poe2.engine import PobEngine,RELEASE_VERSION
engine=PobEngine()
xml=(Path(os.environ['POE2_FIXTURE_DIR'])/'build-1.xml').read_text()
a=engine.calculate(xml)
b=engine.calculate(xml,{'allocateNodes':[17386]})
c=engine.calculate(b['exportCode'])
view=engine.tree(b['exportCode'])
atlas=json.loads(Path('../work/poe2-tree-art/e149e23a/manifest.json').read_bytes())
node=next(n for n in view['nodes'] if n['id']==17386)
assert node['allocated'] and node['icon'] in atlas['icons']
assert a['summary']['passivePoints']==b['summary']['passivePoints']==c['summary']['passivePoints']==0
assert b['stats']['Life']==c['stats']['Life']==a['stats']['Life']+20
assert b['outputSha256']==c['inputSha256'] and b['engineVersion']==RELEASE_VERSION
print(json.dumps(dict(engine=b['engineVersion'],node=node['id'],name=node['name'],life=[r['stats']['Life'] for r in (a,b,c)],passivePoints=b['summary']['passivePoints'],atlas=True,roundtrip=True)))
