"""A scripted HTTP transport for collector tests. No request ever leaves the process.

    fake = FakeTransport()
    fake.add("GET", "/api/v1/monitor/search", fixture("datadog/monitors.json"))
    fake.add("POST", "/graphql", {"data": ...}, match=lambda req: "issues(" in req.json["query"])

A route's response may be a JSON-able value (status 200), a `(status, value)` or
`(status, value, headers)` tuple, a callable taking the `Seen` request, or a list of
any of these, consumed one per call (the last one repeats). Unmatched requests fail
the test loudly.
"""
from __future__ import annotations

import json
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from em_harness.collectors.http import Request, Response, TransportError

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


@dataclass
class Seen:
    method: str
    url: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    json: Any

    def q(self, key: str) -> str | None:
        vals = self.query.get(key)
        return vals[0] if vals else None


@dataclass
class Route:
    method: str
    path: str
    response: Any
    match: Callable[[Seen], bool] | None = None
    calls: int = 0


@dataclass
class FakeTransport:
    routes: list[Route] = field(default_factory=list)
    seen: list[Seen] = field(default_factory=list)

    def add(self, method: str, path: str, response: Any, *, match: Callable[[Seen], bool] | None = None) -> Route:
        r = Route(method, path, response, match)
        self.routes.append(r)
        return r

    def __call__(self, req: Request) -> Response:
        parts = urllib.parse.urlsplit(req.url)
        body = json.loads(req.body) if req.body else None
        seen = Seen(req.method, req.url, parts.path, urllib.parse.parse_qs(parts.query), dict(req.headers), body)
        self.seen.append(seen)
        for r in self.routes:
            if r.method == req.method and parts.path.endswith(r.path) and (r.match is None or r.match(seen)):
                resp = r.response
                if isinstance(resp, list) and resp and _is_step_list(resp):
                    resp = resp[min(r.calls, len(resp) - 1)]
                r.calls += 1
                return _respond(resp, seen, req.url)
        raise AssertionError(f"unexpected request: {req.method} {req.url} body={str(body)[:200]}")

    def calls(self, path: str) -> list[Seen]:
        return [s for s in self.seen if s.path.endswith(path)]


class Steps(list):
    """Marks a list of responses to hand out in order (a plain list is a JSON array)."""


def _is_step_list(value: list) -> bool:
    return isinstance(value, Steps)


def _respond(resp: Any, seen: Seen, url: str) -> Response:
    if callable(resp):
        resp = resp(seen)
    if isinstance(resp, BaseException):
        raise resp
    headers: dict[str, str] = {}
    status = 200
    if isinstance(resp, tuple):
        status, resp, *rest = resp
        if rest:
            headers = {k.lower(): v for k, v in rest[0].items()}
    body = resp if isinstance(resp, bytes) else json.dumps(resp).encode()
    return Response(status, headers, body, url)


def transport_error(msg: str = "connection refused") -> TransportError:
    return TransportError(msg)
