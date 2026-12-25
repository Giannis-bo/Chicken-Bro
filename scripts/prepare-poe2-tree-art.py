"""Cloud-only: project pinned PoB release icons into a browser atlas.

Reads the existing official v0.23.1, v0.26.0, v0.27.0 or v0.28.0 portable archive without executing it.
Game artwork belongs to Grinding Gear Games; engine license is retained alongside.
"""
import argparse
import hashlib
import io
import json
import math
from pathlib import Path
import re
import struct
import subprocess
from zipfile import ZipFile
from PIL import Image

PIN = '7d6f530cbdab20389ff8bc6ba97a37ac27f74e41'
RELEASE = '3d6df1a6600976d50131baa5698e606f31e51db5'
RELEASE_ZIP = '4dfb354faa4be433d7de7b48478b406c591117d24daab57d10a6db9d0ff96358'
RELEASE_TREE = '95be1a7d40147d3c8fab7ebed05458d4340882ba8b81c246952d1b03e603b135'


DDS_RELEASES = {
    '20501609561a46fe8b5077e1722a1a727e82b9bdf3b4b92497a7804c8b3454d0': (
        'fe64d19f40608af7595d4a737441c7651aa33e2f', 'v0.27.0',
        '3fa51abb7bd023dfe6575b714bdd5fa0fbb215ed89b4597a571cbe214d8411b0'),
    'c16c5187a75c4ebab14875ec69bd3e67941423b14cc9077f838d424d90a71d60': (
        'e149e23ace8f0af29a50b385d0703c28b3b74701', 'v0.28.0',
        'c03a9d305b8113aec2664d7072e75185a91288abf1f72e0dadb0c561f1f9066e'),
}


def release_atlas(args):
    # 1.0 ships a pre-rendered WebP. Read only the strict numeric rectangle
    # table, without running downloaded Lua or inferring sequential positions.
    with args.archive.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != RELEASE_ZIP:
            raise ValueError('Unexpected PoB release archive')
    tree = (args.pob / 'src/TreeData/1_0/tree.lua').read_bytes()
    with ZipFile(args.archive) as source:
        if (hashlib.sha256(tree).hexdigest() != RELEASE_TREE or
                source.read('TreeData/1_0/tree.lua').replace(b'\r\n', b'\n') != tree):
            raise ValueError('PoB source tree and release do not match')
        atlas = source.read('TreeData/1_0/skills.webp')
    with Image.open(io.BytesIO(atlas)) as image:
        width, height = image.size
        image.verify()
    section = tree.decode().split('spriteCoords={', 1)[1].split('["skills.webp"]={', 1)[1].split('\n\t\t}', 1)[0]
    icons = {}
    for key, h, w, x, y in re.findall(
            r'\["([^"\\]+)"\]=\{\s*h=(\d+),\s*w=(\d+),\s*x=(\d+),\s*y=(\d+)\s*\}', section):
        h, w, x, y = map(int, (h, w, x, y))
        if not w or not h or x + w > width or y + h > height or key in icons:
            raise ValueError('Invalid atlas rectangle')
        icons[key] = dict(x=x, y=y, width=w, height=h)
    if len(icons) != 663 or len(icons) != section.count('"]={'):
        raise ValueError('Incomplete atlas')
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / 'icons.webp').write_bytes(atlas)
    manifest = dict(engineCommit=RELEASE, treeVersion='1_0', treeSha256=RELEASE_TREE, archiveSha256=RELEASE_ZIP,
                    atlasSha256=hashlib.sha256(atlas).hexdigest(), icons=icons,
                    source='https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/releases/tag/v0.26.0')
    (args.output / 'manifest.json').write_text(json.dumps(manifest, separators=(',', ':')))
    (args.output / 'NOTICE.txt').write_text('Path of Exile 2 game artwork: Grinding Gear Games.\n'
        'Extracted from Path of Building Community PoE2 v0.26.0.\n' + (args.pob / 'LICENSE.md').read_text())
    print(json.dumps({'icons': len(icons), 'atlasBytes': len(atlas), 'engineCommit': RELEASE}))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--pob', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--previous', action='store_true', help='Use v0.26.0 for saved 1.0 builds')
    parser.add_argument('--tree', choices=('0_5', '1_0'), default='0_5')
    args = parser.parse_args()
    current = args.tree == '1_0'
    if current and args.previous:
        return release_atlas(args)
    archive_sha = hashlib.file_digest(args.archive.open('rb'), 'sha256').hexdigest()
    folder = 'TreeData/' + args.tree + '/'
    source = ZipFile(args.archive)
    if current:
        if archive_sha not in DDS_RELEASES:
            raise ValueError('Unexpected PoB archive')
        revision, tag, tree_sha = DDS_RELEASES[archive_sha]
        tree_bytes = (args.pob / 'src' / folder / 'tree.lua').read_bytes()
        if (hashlib.sha256(tree_bytes).hexdigest() != tree_sha or
                source.read(folder + 'tree.lua').replace(b'\r\n', b'\n') != tree_bytes):
            raise ValueError('Incorrect 1.0 tree')
    else:
        revision, tag = PIN, 'v0.23.1'
        assert subprocess.check_output(['git', '-C', str(args.pob), 'rev-parse', 'HEAD'], text=True).strip() == PIN
        tree_bytes = (args.pob / 'src' / folder / 'tree.json').read_bytes()
    tree = json.loads((args.pob / 'src' / folder / 'tree.json').read_bytes())
    assert json.loads(source.read(folder + 'tree.json')) == tree
    images = {}
    for filename, mapping in tree['ddsCoords'].items():
        if not (filename.startswith('skills_') or filename.startswith('legion_') and '_BC1' in filename):
            continue
        dds = subprocess.run(['zstd', '-dc'], input=source.read(folder + filename), capture_output=True, check=True).stdout
        assert dds[:4] == b'DDS ' and dds[84:88] == b'DX10'
        height, width = struct.unpack_from('<II', dds, 12)
        mips = max(1, struct.unpack_from('<I', dds, 28)[0])
        fmt, _, _, count, _ = struct.unpack_from('<5I', dds, 128)
        assert fmt in (71, 72, 98, 99), 'Only BC1 and BC7 icons expected'
        block = 8 if fmt in (71, 72) else 16
        stride = sum(max(1, ((width >> level) + 3) // 4) * max(1, ((height >> level) + 3) // 4) * block for level in range(mips))
        assert len(dds) == 148 + count * stride
        header = bytearray(dds[:148]); struct.pack_into('<I', header, 140, 1)
        for name, entry in mapping.items():
            # Quest rewards use a cropped BC7 layer. Other skills fill a BC1 layer.
            index = entry[-1] if isinstance(entry, list) else entry
            assert 1 <= index <= count
            data = bytes(header) + dds[148 + (index - 1) * stride:148 + index * stride]
            image = Image.open(io.BytesIO(data)).convert('RGBA')
            if isinstance(entry, list):
                x, y, w, h, _ = entry
                assert 0 <= x < x + w <= width and 0 <= y < y + h <= height
                image = image.crop((x, y, x + w, y + h))
            images[name] = image.resize((64, 64), Image.Resampling.LANCZOS)
    if current:
        needed = {node['icon'] for node in tree['nodes'].values() if node.get('icon') and not node.get('isOnlyImage')}
        if needed - images.keys():
            raise ValueError('Missing active tree icons: ' + str(sorted(needed - images.keys())[:3]))
    columns = 32
    atlas = Image.new('RGBA', (columns * 64, math.ceil(len(images) / columns) * 64))
    icons = {}
    for index, (name, image) in enumerate(sorted(images.items())):
        x, y = index % columns * 64, index // columns * 64
        atlas.paste(image, (x, y)); icons[name] = dict(x=x, y=y, width=64, height=64)
    args.output.mkdir(parents=True, exist_ok=True)
    atlas.save(args.output / 'icons.webp', quality=90)
    manifest = dict(engineCommit=revision, treeVersion=args.tree, treeSha256=hashlib.sha256(tree_bytes).hexdigest(),
                    archiveSha256=archive_sha, icons=icons,
                    atlasSha256=hashlib.sha256((args.output / 'icons.webp').read_bytes()).hexdigest(),
                    source='https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/releases/tag/' + tag)
    (args.output / 'manifest.json').write_text(json.dumps(manifest, separators=(',', ':')))
    (args.output / 'NOTICE.txt').write_text('Path of Exile 2 game artwork: Grinding Gear Games.\n'
        'Extracted from Path of Building Community PoE2 ' + tag + '.\n' + (args.pob / 'LICENSE.md').read_text())
    print(json.dumps({'icons': len(icons), 'atlasBytes': (args.output / 'icons.webp').stat().st_size, 'engineCommit': revision}))


if __name__ == '__main__': main()
