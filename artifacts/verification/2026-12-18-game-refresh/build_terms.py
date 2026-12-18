"""Pair same-slug cn/us text from saved PoE2DB indexes with exact PoB 1.0 names.

No network, browser or Lua execution. Keep archive translations in their own file. Never infer English names from URLs.
"""
from collections import defaultdict, Counter
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import re
import sys


def read_index(path, locale, kind, classes):
    index = defaultdict(set)
    for category, slug, text in re.findall(
            fr'<a class="([^"]+)"[^>]*href="/{locale}/([^"/?#]+)">([^<]+)</a>', path.read_text()):
        if ((kind == 'gem' and category in ('gem_blue', 'gem_red', 'gem_green')) or
                (kind != 'gem' and category in classes)):
            index[category, slug].add(unescape(text.strip()))
    return index


def main(root):
    glossary = Path('packages/domain/src/poe2-terms.1_0.zh-CN.json')
    tree = root / 'tooling/pob/src/TreeData/1_0/tree.lua'
    gems = root / 'tooling/pob/src/Data/Gems.lua'
    text = tree.read_text()
    classes = set(re.findall(r'integerId=\d+,\s+name="([^"]+)"', text))
    names = {'gem': set(re.findall(r'\bname = "([^"]+)"', gems.read_text())),
             'class': classes, 'ascendancy': set(re.findall(r'id="([^"]+)",\s+internalId="[a-zA-Z0-9]+"', text))}
    pairs = defaultdict(set)
    hashes = {src.name: sha256(src.read_bytes()).hexdigest() for src in (tree, gems)}
    for page, kind in [('Character_class', 'class'), ('Ascendancy_class', 'ascendancy'),
                       ('Skill_Gems', 'gem'), ('Support_Gems', 'gem')]:
        indexes = []
        for locale in ('us', 'cn'):
            path = root / 'inputs' / f'poe-{page}-{locale}.html'
            hashes[path.name] = sha256(path.read_bytes()).hexdigest()
            indexes.append(read_index(path, locale, kind, classes))
        en, cn = indexes
        for key in sorted(en.keys() & cn.keys()):
            if len(en[key]) != 1 or len(cn[key]) != 1:
                continue
            name, localized = next(iter(en[key])), next(iter(cn[key]))
            if name not in names[kind] or not re.search('[\u3400-\u9fff]', localized):
                continue
            if re.findall(r'\b[IVX]+$', name) != re.findall(r'(?<![A-Za-z])[IVX]+$', localized):
                continue
            pairs[kind, name].add((localized, key[1]))
    source_id = 'poe2db-cn-20261218'
    terms = {}
    for (kind, name), matches in sorted(pairs.items()):
        if len(matches) != 1:
            continue
        localized, slug = next(iter(matches))
        terms[kind, name] = {'kind': kind, 'en': name, 'zhCN': localized, 'sourceId': source_id,
                             'sourceUrl': 'https://poe2db.tw/cn/' + slug}
    records = [terms[key] for key in sorted(terms)]
    if len(records) < 200 or not {'Fireball', 'Spark', 'Shadow'}.issubset({t['en'] for t in records}):
        raise ValueError('Cannot verify release vocabulary')
    sources = []
    sources.append({'id': source_id, 'url': 'https://poe2db.tw/cn/', 'accessedAt': '2026-12-18',
                    'locale': 'cn', 'type': 'community game-data reference',
                    'version': '1.0 names confirmed against PoB 0.26.0, no exact hotfix claim'})
    data = {'version': '2026-12-18.1', 'locale': 'zh-CN', 'gameVersion': '1.0 display terms, PoB 0.26.0',
            'sources': sources, 'terms': records}
    glossary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    evidence = {'sources': hashes, 'confirmed': dict(Counter(t['kind'] for t in records)),
                'total': len(records),
                'glossarySha256': sha256(glossary.read_bytes()).hexdigest()}
    (root / 'evidence/term-sources.json').write_text(json.dumps(evidence, indent=2) + '\n')
    print(evidence['confirmed'], len(records))
    print('classes', [(t['en'], t['zhCN']) for t in records if t['kind'] != 'gem'])


if __name__ == '__main__':
    main(Path(sys.argv[1]))
