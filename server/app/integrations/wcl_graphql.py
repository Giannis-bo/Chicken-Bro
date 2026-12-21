"""Deadline-aware, authenticated Warcraft Logs GraphQL for Web and official QQ."""
import json
import os
import re
from collections.abc import Mapping
from math import isfinite
from time import monotonic
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from server.app.integrations.warcraftlogs import (
    WarcraftLogsProviderError,
    chat_warcraftlogs_oauth_token,
    invalidate_chat_warcraftlogs_oauth_token,
    warcraftlogs_timeout_seconds,
)


def _text(value):
    return str(value or "").strip()


def redact_wcl_error(text: Any) -> str:
    value = _text(text)
    for name in (
        "WOW_WARCRAFTLOGS_CLIENT_ID",
        "WOW_WARCRAFTLOGS_CLIENT_SECRET",
        "WOW_WARCRAFTLOGS_API_KEY",
    ):
        secret = os.environ.get(name, "").strip()
        if secret:
            value = value.replace(secret, "[redacted]")
    value = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]+", r"\1[redacted]", value)
    value = re.sub(r"(?i)(client_secret=)[^&\s]+", r"\1[redacted]", value)
    return value[:360]


def warcraftlogs_graphql(
    query: str,
    variables: Mapping[str, Any] | None = None,
    *,
    token: str | None = None,
    timeout_seconds: Any = None,
    locale: str | None = None,
    deadline: float | None = None,
    clock=monotonic,
    opener=urlopen,
    oauth=None,
    invalidate=invalidate_chat_warcraftlogs_oauth_token,
) -> Mapping[str, Any]:
    if locale not in (None, 'zhCN'):
        raise ValueError('unsupported WCL locale')
    request_timeout = warcraftlogs_timeout_seconds(timeout_seconds, env=os.environ)
    started_at = clock()
    if deadline is not None:
        request_timeout = min(request_timeout, deadline - started_at)
    if timeout_seconds is not None:
        try:
            request_timeout = min(request_timeout, float(timeout_seconds))
        except (TypeError, ValueError):
            pass
    if not isfinite(request_timeout) or request_timeout <= 0:
        raise WarcraftLogsProviderError('Warcraft Logs request deadline exhausted')
    graphql_url = 'https://cn.warcraftlogs.com/api/v2/client' if locale == 'zhCN' else os.environ.get(
        "WOW_WARCRAFTLOGS_GRAPHQL_URL",
        "https://www.warcraftlogs.com/api/v2/client",
    ).strip()
    access_token = token or (oauth(request_timeout) if oauth is not None else
                             chat_warcraftlogs_oauth_token(request_timeout, env=os.environ, opener=opener))
    request = Request(
        graphql_url,
        data=json.dumps({"query": query, "variables": dict(variables or {})}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "User-Agent": "wow-mini-program-wcl-sync",
            **({'Accept-Language': 'zh-CN'} if locale == 'zhCN' else {}),
        },
        method="POST",
    )
    remaining_timeout = request_timeout - (clock() - started_at)
    if remaining_timeout <= 0:
        raise WarcraftLogsProviderError('Warcraft Logs request deadline exhausted')
    try:
        with opener(request, timeout=remaining_timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        if error.code in (401, 403) and token is None:
            invalidate(access_token, env=os.environ, opener=opener)
        raise
    if clock() - started_at >= request_timeout:
        raise WarcraftLogsProviderError('Warcraft Logs request deadline exhausted')
    if not isinstance(payload, Mapping):
        raise RuntimeError("Warcraft Logs GraphQL response was invalid")
    errors = payload.get("errors")
    if errors:
        message = "; ".join(
            _text(item.get("message") if isinstance(item, Mapping) else item)
            for item in errors
        )
        data = payload.get("data")
        report = (data.get("reportData") or {}).get("report") if isinstance(data, Mapping) else None
        if isinstance(report, Mapping) and report.get("fights"):
            return {**data, "_fieldErrors": [redact_wcl_error(message)[:1000]]}
        raise RuntimeError(redact_wcl_error(message or "Warcraft Logs GraphQL returned errors"))
    data = payload.get("data")
    return data if isinstance(data, Mapping) else {}
