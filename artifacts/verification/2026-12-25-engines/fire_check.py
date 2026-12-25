"""Check an actual 1.0.1 passive change using a single synthetic Fireball export."""
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd()))
from server.app.poe2.engine import PobEngine, RELEASE_VERSION, PREVIOUS_VERSION, pinned_engine

factory = PobEngine()
xml = (Path(os.environ['POE2_FIXTURE_DIR']).parent / 'fixtures-previous/build-1.xml').read_text()
results = []
for version, pct in ((PREVIOUS_VERSION, 10), (RELEASE_VERSION, 12)):
    engine = pinned_engine(factory, version)
    result = engine.calculate(xml, {'allocateNodes': [25763]})
    tree = engine.tree(result['exportCode'])
    node = next(n for n in tree['nodes'] if n['id'] == 25763)
    assert node['allocated'] and f'{pct}% increased Fire Damage' in node['stats']
    assert tree['engineVersion'] == result['engineVersion'] == version
    assert result['stats']['CombinedDPS'] > 0
    results.append(dict(version=version, node=node['id'], fireDamagePercent=pct,
                        dps=result['stats']['CombinedDPS'], points=result['summary']['passivePoints'],
                        inputHash=result['inputSha256']))
assert results[0]['inputHash'] == results[1]['inputHash']
print(json.dumps(results, indent=2))
