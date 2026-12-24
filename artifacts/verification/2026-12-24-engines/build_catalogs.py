"""Cloud-only offline rebuild. Run from an isolated source tree at the previous or current revision."""
import csv
import hashlib
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path.cwd()))
from scripts.simc.build_experiment_catalogs import build_items
from scripts.build_simc_localization_catalog import build_catalog

REVISION = '6555dfdacb616da4e57ae7e8e7b064d7cb4e3362'
BUILD = '12.1.7.71586'
PREVIOUS = '12.1.7.71535'
DATA = Path('server/app/simulation/data')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, data):
    path.write_text(json.dumps(data, separators=(',', ':'), ensure_ascii=False) + '\n')


def verify_edges(csv_dir, paths):
    meta = json.loads((csv_dir / 'TraitEdge.enUS.csv.json').read_text())
    source = csv_dir / 'TraitEdge.enUS.csv'
    if (meta['sha256'] != sha(source) or f'TraitEdge.{BUILD}.csv' not in meta['contentDisposition']
            or meta['url'] != f'https://wago.tools/db2/TraitEdge/csv?build={BUILD}&locale=enUS'):
        raise ValueError('TraitEdge provenance')
    with source.open(encoding='utf-8-sig') as stream:
        edges = {(int(r['LeftTraitNodeID']), int(r['RightTraitNodeID']))
                 for r in csv.DictReader(stream) if r['Type'] == '2'}
    counts = {}
    for sid, graph in paths['specs'].items():
        nodes = graph['nodes']
        ids = set(map(int, nodes))
        filtered = {(a, b) for a, b in edges if a in ids and b in ids}
        previous = {(int(k), c) for k, v in nodes.items() for c in v['children'] if c in ids}
        if not filtered or filtered != previous:
            raise ValueError(f'Specialization {sid} needs a reviewed graph update')
        counts[sid] = len(filtered)
    if len(counts) != 33:
        raise ValueError('Unexpected graph coverage')
    paths['exactBuildEdgeVerification'] = {'build': BUILD, 'source': meta, 'counts': counts}


def build(source, csv_dir):
    raw = (source / 'trait_data.inc').read_text().split('} };')[0]
    rows = [json.loads(line.strip().rstrip(',').replace('{', '[').replace('}', ']'))
            for line in raw.splitlines()[2:] if line.strip().startswith('{')]
    if (not raw.startswith('// Player trait definitions, wow build ' + BUILD)
            or len(rows) != int(re.search(r'trait_data_t, (\d+)', raw)[1])):
        raise ValueError('Unexpected SimC source')
    traits_file = DATA / 'traits-12.1.0.json'
    traits = json.loads(traits_file.read_text())
    compact = [[r[i] for i in (0, 1, 2, 3, 4, 10, 11, 14, 15, 16, 17)] for r in rows]
    # Only non-class rows in tree 6 changed. Do not carry the provider graph
    # forward if any playable class changed its ordering, ranks or geometry.
    def playable(records):
        return [r for r in records if r[:2] != [6, 0]]
    if traits['build'] not in (PREVIOUS, BUILD) or playable(compact) != playable(traits['rows']):
        raise ValueError('Unexpected class trait change')
    spec_file = source / 'sc_specialization_data.inc'
    specs = {sid: re.sub(r'^(DEATH_KNIGHT|DEMON_HUNTER|[A-Z]+)_', '', name).lower()
             for name, sid in re.findall(r'([A-Z_]+)\s*=\s*(\d+)', spec_file.read_text())
             if sid in traits['specializations']}
    if specs != traits['specializations']:
        raise ValueError('Specialization mapping changed')
    traits.update(revision=REVISION, build=BUILD, sourceSha256=sha(source / 'trait_data.inc'),
                  rows=compact, specializationsSourceSha256=sha(spec_file))
    labels = {k: traits[k] for k in ('revision', 'build', 'sourcePath', 'sourceSha256')}
    labels['entries'] = {str(r[2]): {'name': r[13], 'spellId': r[7], 'requiredPoints': r[5]} for r in rows}
    path_file = DATA / 'trait-paths-12.1.0.json'
    paths = json.loads(path_file.read_text())
    verify_edges(csv_dir, paths)
    paths.update(revision=REVISION, build=BUILD, engineSourceSha256=traits['sourceSha256'])
    write(traits_file, traits)
    write(DATA / 'trait-labels-12.1.0.json', labels)
    write(path_file, paths)
    items = DATA / 'item-variants-12.1.0.json'
    build_items(source, items, (traits, [dict(zip(traits['columns'], row)) for row in compact]))
    variants = json.loads(items.read_text())
    if not variants['items'] or not variants['upgrades']:
        raise ValueError('Empty equipment catalog')
    evidence = [json.loads(p.read_text()) for p in sorted(csv_dir.glob('*.csv.json'))
                if not p.name.startswith('TraitEdge.')]
    write(csv_dir / 'manifest.json', {'build': BUILD, 'retrievedAt': '2026-12-24', 'sources': evidence})
    locale = DATA / 'localization' / BUILD
    locale.mkdir(exist_ok=True)
    rules = json.loads((locale.parent / PREVIOUS / 'engine-rules.json').read_text())
    rules.update(build=BUILD, sourceCommit=REVISION)
    (locale / 'engine-rules.json').write_text(json.dumps(rules, indent=2, ensure_ascii=False) + '\n')
    report = json.loads((locale.parent / PREVIOUS / 'report-rules.json').read_text())
    report.update(build=BUILD, sourceCommit=REVISION)
    write(locale / 'report-rules.json', report)
    result = build_catalog(csv_dir, locale)
    print(json.dumps({'build': BUILD, 'commit': REVISION, 'rows': len(rows), 'specs': len(paths['specs']),
                      'items': len(variants['items']), 'upgrades': len(variants['upgrades']),
                      'localization': result['counts'], 'catalog': result['sha256'],
                      'files': {f.name: sha(f) for f in DATA.glob('*-12.1.0.json')}}))


if __name__ == '__main__':
    build(Path(sys.argv[1]) / 'engine/dbc/generated', Path(sys.argv[2]))
