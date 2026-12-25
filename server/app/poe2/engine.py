"""Bounded data-only inputs and isolated calls to the pinned cloud PoB engine."""

import base64
from contextlib import contextmanager
import fcntl
import binascii
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zlib
from urllib.parse import urlencode


MAX_SOURCE_BYTES = 2_000_000
RELEASE_VERSION = 'v0.28.0@e149e23ace8f0af29a50b385d0703c28b3b74701'
PREVIOUS_VERSION = 'v0.27.0@fe64d19f40608af7595d4a737441c7651aa33e2f'
VERSION_026 = 'v0.26.0@3d6df1a6600976d50131baa5698e606f31e51db5'
LEGACY_VERSION = 'v0.23.1@7d6f530cbdab20389ff8bc6ba97a37ac27f74e41'
LEGACY_TREES = frozenset({'0_1', '0_2', '0_3', '0_4', '0_5'})
ARCHIVE_ROOTS = {PREVIOUS_VERSION: 'POE2_PREVIOUS_RUNTIME_ROOT',
                 VERSION_026: 'POE2_026_RUNTIME_ROOT',
                 LEGACY_VERSION: 'POE2_LEGACY_RUNTIME_ROOT'}
ENGINE_TREES = {RELEASE_VERSION: frozenset({'1_0'}), PREVIOUS_VERSION: frozenset({'1_0'}),
                VERSION_026: frozenset({'1_0'}),
                LEGACY_VERSION: LEGACY_TREES}
# The 1.0 releases share a wrapper and LuaJIT. Pin the calculation and tree too.
ENGINE_FILES = {
    RELEASE_VERSION: ('c23402983ee99e683108f3da7182a67837fd76bf3594ae5cb91906ce691e16ad',
                      '32f5a5f64e34bb9aeeed2ef695321b1422dbcd2b8611fe7b8929f6bd12978282',
                      '57f83ce36dabf2b2eb3b7f52dc9a1d8c570f411f13f087e9920a6bcf20364799',
                      'c03a9d305b8113aec2664d7072e75185a91288abf1f72e0dadb0c561f1f9066e'),
    PREVIOUS_VERSION: ('c23402983ee99e683108f3da7182a67837fd76bf3594ae5cb91906ce691e16ad',
                      '32f5a5f64e34bb9aeeed2ef695321b1422dbcd2b8611fe7b8929f6bd12978282',
                      '72738d02bd817a358e615d7b1649eee466ccdb8a438f8a98e4b2d2dfbbefedba',
                      '3fa51abb7bd023dfe6575b714bdd5fa0fbb215ed89b4597a571cbe214d8411b0'),
    VERSION_026: ('c23402983ee99e683108f3da7182a67837fd76bf3594ae5cb91906ce691e16ad',
                       '32f5a5f64e34bb9aeeed2ef695321b1422dbcd2b8611fe7b8929f6bd12978282',
                       '5b18008c04098b77008700dd4f2be1270922209df944200b8a8661b3bf84a30a',
                       '95be1a7d40147d3c8fab7ebed05458d4340882ba8b81c246952d1b03e603b135'),
    LEGACY_VERSION: ('39b47bc372ae2a96e8d719b1ae2a0c778218f2144b5225253cab0a1c0d9dfc63',
                     '0a700d653c9f38b8bfbc732707815b2833eb65b2c9af5d4f7eb706278f0859ed',
                     'eb76d3d8be967c5bca79062c79cf4693d182b652bb2b2418c07fa7da16f91435',
                     'f737d85016b834fcf56c961fd5fd93e1add172f01600fbf6d0f4f0a95e5af848'),
}
CONFIG_KEYS = frozenset({
    'enemyLevel', 'enemyIsBoss', 'enemyPhysicalReduction', 'enemyFireResist',
    'enemyColdResist', 'enemyLightningResist', 'enemyChaosResist',
    'conditionEnemyShocked', 'conditionEnemyChilled', 'conditionEnemyIgnited',
    'conditionFullLife', 'conditionLowLife', 'conditionStationary',
    'usePowerCharges', 'useFrenzyCharges', 'useEnduranceCharges',
})
ITEM_SLOTS = frozenset({'Weapon 1', 'Weapon 2', 'Helmet', 'Body Armour', 'Gloves',
                        'Boots', 'Amulet', 'Ring 1', 'Ring 2', 'Belt'})


@contextmanager
def engine_slot(wait_seconds: float = 10):
    path = os.environ.get('POE2_ENGINE_LOCK', '/tmp/chickenbro-poe2-engine.lock')
    with open(path, 'a') as handle:
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RuntimeError('POE2_ENGINE_BUSY') from None
                time.sleep(0.1)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


_TIMINGS = logging.getLogger(__name__)
_TIMINGS.setLevel(logging.INFO)
if not _TIMINGS.hasHandlers():
    _TIMINGS.addHandler(logging.StreamHandler())


@contextmanager
def engine_time_budget(*, view_tree: bool):
    # A tree read may borrow from its 45 s process allowance for queueing.
    # Jobs keep the original 10 + 45 s ceiling inside their 60 s lease.
    deadline = time.monotonic() + 55
    started = time.perf_counter()
    acquired = None
    outcome = 'error'
    try:
        with engine_slot(30 if view_tree else 10):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('POE2_ENGINE_BUSY')
            acquired = time.perf_counter()
            yield min(45, remaining)
            outcome = 'completed'
    except subprocess.TimeoutExpired:
        outcome = 'timeout'
        raise
    except RuntimeError as exc:
        if str(exc) == 'POE2_ENGINE_BUSY':
            outcome = 'busy'
        raise
    finally:
        ended = time.perf_counter()
        boundary = ended if acquired is None else acquired
        _TIMINGS.info('poe2_engine kind=%s wait_ms=%d execute_ms=%d outcome=%s',
                      'tree' if view_tree else 'calculation', round((boundary - started) * 1000),
                      round((ended - boundary) * 1000), outcome)


def decode_build(source: str, *, preserve_export_bytes: bool = False) -> str:
    """Use identical XML bytes for paste, share-code import and new exports.

    Older jobs hashed the encoded export's untrimmed XML. Their tree view must
    reproduce that exact input. Stored source XML was always trimmed by calculate.
    """
    if not isinstance(source, str) or not source.strip() or len(source.encode()) > MAX_SOURCE_BYTES:
        raise ValueError('POE2_BUILD_INPUT_INVALID')
    source = source.strip()
    if source.startswith('<'):
        xml = source
    else:
        try:
            packed = base64.b64decode(source + '=' * (-len(source) % 4), altchars=b'-_', validate=True)
            decoder = zlib.decompressobj()
            data = decoder.decompress(packed, MAX_SOURCE_BYTES + 1)
            if len(data) > MAX_SOURCE_BYTES or not decoder.eof or decoder.unused_data:
                raise ValueError('POE2_BUILD_EXPANSION_INVALID')
            xml = data.decode('utf-8')
            if not preserve_export_bytes:
                xml = xml.strip()
        except (ValueError, UnicodeError, zlib.error, binascii.Error) as exc:
            raise ValueError('POE2_BUILD_INPUT_INVALID') from exc
    if '<!DOCTYPE' in xml.upper() or '<!ENTITY' in xml.upper():
        raise ValueError('POE2_BUILD_XML_UNSAFE')
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError('POE2_BUILD_XML_INVALID') from exc
    if root.tag != 'PathOfBuilding2' or root.find('Build') is None:
        raise ValueError('POE2_BUILD_FORMAT_INVALID')
    return xml


def active_tree_version(xml: str) -> str:
    """Read the active spec only. Build.targetVersion is the file format."""
    tree = ET.fromstring(xml).find('Tree')
    if tree is None:
        return ''
    specs = tree.findall('Spec')
    active = tree.get('activeSpec', '1')
    if not active.isascii() or not active.isdigit() or len(active) > 5 or not 1 <= int(active) <= len(specs):
        raise ValueError('POE2_ACTIVE_SPEC_INVALID')
    return specs[int(active) - 1].get('treeVersion', '')


def calculation_version(stored: str) -> str:
    if not isinstance(stored, str) or stored not in ENGINE_TREES:
        raise RuntimeError('POE2_ENGINE_VERSION_MISMATCH')
    return stored


def pinned_engine(engine, stored: str):
    """Only server-side, known installations can be selected by stored identity."""
    calculation_version(stored)
    if not isinstance(engine, PobEngine) or stored == engine.version:
        return engine
    if stored in ARCHIVE_ROOTS and engine.version == RELEASE_VERSION:
        return engine.archive(stored)
    raise RuntimeError('POE2_ENGINE_VERSION_MISMATCH')


def validate_changes(changes: dict | None) -> dict:
    if changes is None:
        return {}
    if not isinstance(changes, dict) or set(changes) - {'level', 'mainSocketGroup', 'skillGroups', 'items', 'config', 'allocateNodes', 'deallocateNodes'}:
        raise ValueError('POE2_CHANGES_INVALID')
    for key, maximum in [('level', 100), ('mainSocketGroup', 100)]:
        if key in changes and (type(changes[key]) is not int or not 1 <= changes[key] <= maximum):
            raise ValueError('POE2_CHANGES_INVALID')
    if 'skillGroups' in changes:
        groups = changes['skillGroups']
        if not isinstance(groups, list) or not 1 <= len(groups) <= 10:
            raise ValueError('POE2_SKILLS_INVALID')
        seen = set()
        for group in groups:
            if (not isinstance(group, dict) or set(group) != {'index', 'gems'}
                    or type(group['index']) is not int or not 1 <= group['index'] <= 100
                    or group['index'] in seen or not isinstance(group['gems'], list)
                    or not 1 <= len(group['gems']) <= 6):
                raise ValueError('POE2_SKILLS_INVALID')
            seen.add(group['index'])
            for gem in group['gems']:
                if (not isinstance(gem, dict) or set(gem) != {'name', 'level', 'quality'}
                        or not isinstance(gem['name'], str) or not 1 <= len(gem['name']) <= 100
                        or type(gem['level']) is not int or not 1 <= gem['level'] <= 40
                        or type(gem['quality']) is not int or not 0 <= gem['quality'] <= 30):
                    raise ValueError('POE2_SKILLS_INVALID')
    if 'config' in changes:
        config = changes['config']
        if not isinstance(config, dict) or set(config) - CONFIG_KEYS:
            raise ValueError('POE2_CONFIG_UNSUPPORTED')
        for key, value in config.items():
            if key == 'enemyIsBoss':
                if value not in ('None', 'Boss', 'Pinnacle'):
                    raise ValueError('POE2_CONFIG_INVALID')
            elif key.startswith(('condition', 'use')):
                if type(value) is not bool:
                    raise ValueError('POE2_CONFIG_INVALID')
            elif type(value) not in (int, float) or not -200 <= value <= 1000:
                raise ValueError('POE2_CONFIG_INVALID')
        # JSONB and Lua treat 80 and 80.0 as the same value. Use the same
        # representation for both the job key and Chat research accounting.
        changes = {**changes, 'config': {
            name: int(value) if type(value) is float and value.is_integer() else value
            for name, value in config.items()
        }}
    if 'items' in changes:
        items = changes['items']
        if not isinstance(items, list) or len(items) > 10:
            raise ValueError('POE2_ITEMS_INVALID')
        seen = set()
        for item in items:
            if (not isinstance(item, dict) or set(item) != {'slot', 'text'}
                    or item['slot'] not in ITEM_SLOTS or item['slot'] in seen
                    or not isinstance(item['text'], str) or not 1 <= len(item['text']) <= 16000):
                raise ValueError('POE2_ITEMS_INVALID')
            seen.add(item['slot'])
    for key in ('allocateNodes', 'deallocateNodes'):
        if key in changes:
            nodes = changes[key]
            if (not isinstance(nodes, list) or len(nodes) > 30 or
                    any(type(node) is not int or not 0 <= node <= 1000000 for node in nodes)
                    or len(set(nodes)) != len(nodes)):
                raise ValueError('POE2_NODES_INVALID')
    return changes


def crafting_import_link(item_text: str) -> str:
    if not isinstance(item_text, str) or not 1 <= len(item_text.strip()) <= 16000:
        raise ValueError('POE2_ITEM_INPUT_INVALID')
    return 'https://beta.craftofexile.com/?' + urlencode({'game': 'poe2', 'eimport': item_text})


class PobEngine:
    def __init__(self, root: str | None = None, lua: str | None = None, *, env=None):
        env = os.environ if env is None else env
        self.root = Path(root or env.get('POE2_POB_ROOT', '/nonexistent/poe2')).resolve()
        self.lua = lua or env.get('POE2_LUAJIT', '/nonexistent/luajit')
        self.version = env.get('POE2_ENGINE_VERSION') or 'unverified'
        self.libraries = {name: env['POE2_' + name]
                          for name in ('LD_LIBRARY_PATH', 'LUA_PATH', 'LUA_CPATH')
                          if env.get('POE2_' + name)}
        self._archive_roots = {version: env.get(key, '') for version, key in ARCHIVE_ROOTS.items()}

    def archive(self, version):
        if version not in ARCHIVE_ROOTS:
            raise RuntimeError('POE2_ENGINE_VERSION_MISMATCH')
        legacy = version == LEGACY_VERSION
        base = Path(self._archive_roots[version])
        if not base.is_absolute():
            raise RuntimeError('POE2_LEGACY_ENGINE_UNAVAILABLE')
        binary = 'luajit' if legacy else 'luajit-new'
        engine = PobEngine(str(base / 'pob'), str(base / 'root/usr/bin' / binary), env={})
        engine.version = version
        lib = base / 'root/usr/lib/x86_64-linux-gnu'
        lua = engine.root / 'runtime/lua'
        engine.libraries = {'LD_LIBRARY_PATH': str(lib), 'LUA_CPATH': f'{lib}/lua/5.1/?.so;;',
                            'LUA_PATH': f'{lua}/?.lua;{lua}/?/init.lua;;'}
        return engine

    def child_environment(self) -> dict:
        return {**{key: os.environ[key] for key in ('PATH', 'LANG', 'LD_LIBRARY_PATH', 'LUA_PATH', 'LUA_CPATH')
                   if key in os.environ}, **self.libraries}

    def tree(self, source: str) -> dict:
        return self.calculate(source, view_tree=True)

    def require_available(self) -> None:
        calculation_version(self.version)
        src = self.root / 'src'
        tree = '0_5/tree.json' if self.version == LEGACY_VERSION else '1_0/tree.lua'
        files = (src / 'HeadlessWrapper.lua', Path(self.lua), src / 'Modules/CalcOffence.lua', src / 'TreeData' / tree)
        try:
            if not os.access(self.lua, os.X_OK):
                raise OSError()
            for path, expected in zip(files, ENGINE_FILES[self.version], strict=True):
                with path.open('rb') as stream:
                    if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
                        raise RuntimeError('POE2_ENGINE_VERSION_MISMATCH')
        except OSError:
            raise RuntimeError('POE2_LEGACY_ENGINE_UNAVAILABLE' if self.version != RELEASE_VERSION
                               else 'POE2_ENGINE_UNAVAILABLE') from None

    def require_both(self) -> None:
        """Check both the default runtime and every supported archive."""
        if self.version != RELEASE_VERSION:
            raise RuntimeError('POE2_ENGINE_VERSION_MISMATCH')
        self.require_available()
        for version in ARCHIVE_ROOTS:
            self.archive(version).require_available()

    def preflight(self, xml: str, version: str) -> None:
        """Check a saved build before the queue reserves a research attempt."""
        engine = pinned_engine(self, version)
        engine.require_available()
        if active_tree_version(xml) not in ENGINE_TREES[version]:
            raise ValueError('POE2_TREE_VERSION_UNSUPPORTED')

    def calculate(self, source: str, changes: dict | None = None, *, view_tree: bool = False) -> dict:
        xml = decode_build(source, preserve_export_bytes=view_tree)
        changes = validate_changes(changes)
        tree_version = active_tree_version(xml)
        calculation_version(self.version)
        if self.version == RELEASE_VERSION and tree_version in LEGACY_TREES:
            return self.archive(LEGACY_VERSION).calculate(source, changes, view_tree=view_tree)
        if tree_version not in ENGINE_TREES[self.version]:
            raise ValueError('POE2_TREE_VERSION_UNSUPPORTED')
        self.require_available()
        with tempfile.TemporaryDirectory(prefix='poe2-job-') as directory:
            payload = Path(directory) / 'input.json'
            output = Path(directory) / 'output.json'
            payload.write_text(json.dumps({'xml': xml, 'changes': changes, 'viewTree': view_tree,
                                           'splitItemConstructor': self.version != LEGACY_VERSION}), encoding='utf-8')
            env = self.child_environment()
            env.update({'HOME': directory, 'POE2_INPUT': str(payload), 'POE2_OUTPUT': str(output)})
            command = ['/usr/bin/prlimit', '--as=1073741824', '--cpu=40', '--nofile=128', '--',
                       sys.executable, str(Path(__file__).with_name('engine_runner.py')),
                       self.lua, str(Path(__file__).with_name('bridge.lua'))]
            try:
                with engine_time_budget(view_tree=view_tree) as timeout:
                    result = subprocess.run(command, cwd=self.root / 'src', env=env,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                        timeout=timeout, check=False)
                    if result.returncode != 0 or not output.is_file() or output.stat().st_size > 4_000_000:
                        raise RuntimeError('POE2_ENGINE_FAILED')
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError('POE2_ENGINE_TIMEOUT') from exc
            response = json.loads(output.read_text())
        if not isinstance(response, dict):
            raise ValueError('POE2_ENGINE_INVALID_RESULT')
        if response.get('error'):
            raise ValueError(str(response['error'])[:200])
        response['inputSha256'] = hashlib.sha256(xml.encode()).hexdigest()
        effective = response if view_tree else response.get('summary', {})
        if tree_version and effective.get('treeVersion') != tree_version:
            raise ValueError('POE2_TREE_VERSION_MISMATCH')
        response['engineVersion'] = self.version
        if view_tree:
            return response
        export_xml = decode_build(response.pop('exportXml', ''))
        if active_tree_version(export_xml) != tree_version:
            raise ValueError('POE2_TREE_VERSION_MISMATCH')
        response['exportCode'] = base64.urlsafe_b64encode(zlib.compress(export_xml.encode())).decode()
        response['outputSha256'] = hashlib.sha256(export_xml.encode()).hexdigest()
        response['changes'] = changes
        return response
