"""Offline transport check. Never instantiate the QQ gateway or supply credentials for the QQ service."""
import json
import os
from pathlib import Path
import sys
import tomllib
import time

sys.path.insert(0, os.getcwd())
from server.app.chickenbro.codex_adapter import _load_profile, _repair_profile
from server.app.channels.qq_official.guidance import DefaultGuidance

profile = os.environ['WOW_CODEX_PROFILE']
config = _repair_profile(_load_profile(profile))
assert config['model'] == 'gpt-6.3-astra' and config['model_reasoning_effort'] == 'xhigh'
assert all(not v.get('enabled', True) for v in config['mcp_servers'].values())
assert config['web_search'] == 'disabled' and not config['features']['shell_tool']
assert not any(k in os.environ for k in ('WOW_DATABASE_URL', 'PGPASSWORD', 'WOW_QQ_APP_KEY'))
assert os.path.realpath(os.environ['WOW_CODEX_BIN']).endswith('/0.179.0-x86_64-unknown-linux-musl/bin/codex')
reply = DefaultGuidance.configured().reply('鸡哥，怎么查魔兽角色？')
print(json.dumps({k: v for k, v in reply.items() if k in ('status', 'seconds', 'modelCalls', 'version', 'errorCode', 'text')},
                 ensure_ascii=False))
assert reply['status'] == 'ready' and reply['modelCalls'] == 1 and '/角色查询' in reply['text']
