"""Shared read-only JSON transport for approved game data providers."""
from typing import Mapping, Protocol


class SourceHttpError(RuntimeError):
    def __init__(self, status_code: int = 502):
        self.status_code = int(status_code)
        super().__init__("source request failed")


class SourceHttpGateway(Protocol):
    def fetch_json(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        method: str = "GET",
        json_body: Mapping[str, object] | None = None,
    ) -> object:
        raise NotImplementedError


class HttpxSourceGateway:
    """Read-only HTTP gateway with redirects disabled at the source boundary."""

    def __init__(self, *, timeout_seconds: int = 15):
        self._timeout_seconds = max(1, int(timeout_seconds))

    def fetch_json(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        method: str = "GET",
        json_body: Mapping[str, object] | None = None,
    ) -> object:
        try:
            import httpx
        except ImportError as error:
            raise SourceHttpError(503) from error
        try:
            with httpx.Client(
                timeout=self._timeout_seconds,
                follow_redirects=False,
                headers={"User-Agent": "chickenbro-simc/1", **dict(headers or {})},
            ) as client:
                response = client.request(method, url, json=json_body)
                if 300 <= response.status_code < 400:
                    raise SourceHttpError(502)
                if response.status_code == 404:
                    raise SourceHttpError(404)
                if response.status_code in {401, 403}:
                    raise SourceHttpError(403)
                if response.status_code >= 400:
                    raise SourceHttpError(502)
                response_host = str(getattr(getattr(response, "url", None), "host", "") or "").lower()
                if response_host and response_host not in {
                    "raider.io",
                    "www.raider.io",
                    "warcraftlogs.com",
                    "www.warcraftlogs.com",
                } and not (
                    response_host.endswith(".api.blizzard.com")
                    or response_host == "gateway.battlenet.com.cn"
                ):
                    raise SourceHttpError(502)
                return response.json()
        except SourceHttpError:
            raise
        except Exception as error:
            raise SourceHttpError(502) from error


def fetch_source_json(
    client: object,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    method: str = "GET",
    json_body: Mapping[str, object] | None = None,
) -> object:
    if hasattr(client, "fetch_json"):
        fetch = getattr(client, "fetch_json")
        try:
            return fetch(url, headers=headers, method=method, json_body=json_body)
        except TypeError:
            return fetch(url, headers=headers)
    if callable(client):
        return client(url)
    raise SourceHttpError(503)
