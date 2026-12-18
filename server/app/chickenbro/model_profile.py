"""Shared, local-only validation of the effective service profile."""

import re
import tomllib
from collections.abc import Mapping
from pathlib import Path


SERVICE_MODEL = 'gpt-6.3-astra'
SERVICE_EFFORT = 'xhigh'
SERVICE_PROFILES = frozenset({'chickenbro-production', 'chickenbro-candidate', 'chickenbro-official'})


def read_profile(profile: str | None, env: Mapping[str, str]) -> dict:
    managed = (env.get('WOW_APP_ENV') == 'production' or bool(env.get('POE2_LEGACY_RUNTIME_ROOT'))
               or profile in SERVICE_PROFILES)
    if not profile:
        if managed:
            raise ValueError('missing service profile')
        return {}
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', profile):
        raise ValueError('invalid profile name')
    root = Path(env.get('CODEX_HOME') or env.get('WOW_CODEX_HOME') or Path.home() / '.codex')
    with (root / f'{profile}.config.toml').open('rb') as source:
        raw = source.read(262145)
    if len(raw) > 262144:
        raise ValueError('oversized profile')
    config = tomllib.loads(raw.decode('utf-8'))
    if managed and (config.get('model'), config.get('model_reasoning_effort')) != (SERVICE_MODEL, SERVICE_EFFORT):
        raise ValueError('service model or effort mismatch')
    return config
