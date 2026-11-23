"""The one HTTP client every collector uses.

Standard library only. It does four things the collectors would otherwise each get
slightly wrong:

- Retries transient failures: 429, 5xx (a 503 that clears a minute later is common)
  and connection errors or timeouts, with exponential backoff. A `Retry-After`
  header in seconds wins over the computed pause, up to a cap. A 403 that carries
  `Retry-After` is a rate limit too and is retried.
- Never retries a request that may have changed something. `retry=False` sends it
  exactly once, and `graphql()` sets that automatically for mutations, because a 5xx
  does not prove the write did not land.
- Optionally paces calls (`min_interval`) for APIs that throttle bursts.
- Keeps query strings out of error messages; they can carry search terms.

Tests replace the network with a `transport`: any callable that takes a `Request`
and returns a `Response` (see tests/http_fake.py).
"""
from __future__ import annotations

import json as jsonlib
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence

Params = Mapping[str, Any] | Sequence[tuple[str, Any]] | None
DEFAULT_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
MAX_PAGES = 1000


@dataclass
class Request:
    method: str
    url: str
    headers: dict[str, str]
    body: bytes | None
    timeout: float


@dataclass
class Response:
    status: int
    headers: dict[str, str]  # lower-cased names
    body: bytes
    url: str = ""

    def json(self) -> Any:
        text = self.body.decode("utf-8") if self.body else ""
        return jsonlib.loads(text) if text.strip() else None

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())


class HttpError(RuntimeError):
    def __init__(self, status: int, url: str, body: bytes = b""):
        self.status = status
        self.url = url
        self.body = body
        snippet = body[:200].decode("utf-8", "replace").replace("\n", " ").strip()
        super().__init__(f"HTTP {status} from {url}" + (f": {snippet}" if snippet else ""))


class TransportError(RuntimeError):
    """The request never got an HTTP answer (connection refused, DNS, timeout)."""


class GraphQLError(RuntimeError):
    """The server answered with a GraphQL `errors` body. A query bug, never retried."""


class PaginationLimit(RuntimeError):
    """A listing kept going past the page cap; refusing to return a silently clipped list."""


def safe_url(url: str) -> str:
    p = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, "", ""))


def urllib_transport(req: Request) -> Response:
    r = urllib.request.Request(req.url, data=req.body, method=req.method, headers=req.headers)
    try:
        with urllib.request.urlopen(r, timeout=req.timeout) as resp:
            return Response(resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read(), req.url)
    except urllib.error.HTTPError as e:
        headers = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
        return Response(e.code, headers, e.read() or b"", req.url)
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
        reason = getattr(e, "reason", None) or e
        raise TransportError(f"{req.method} {safe_url(req.url)}: {reason}") from e


def _encode(params: Params) -> str:
    if not params:
        return ""
    items = params.items() if isinstance(params, Mapping) else params
    pairs: list[tuple[str, str]] = []
    for k, v in items:
        if v is None:
            continue
        if isinstance(v, (list, tuple)):
            pairs += [(k, _scalar(x)) for x in v]
        else:
            pairs.append((k, _scalar(v)))
    return urllib.parse.urlencode(pairs)


def _scalar(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


class HttpClient:
    def __init__(self, base_url: str = "", *, headers: Mapping[str, str] | None = None,
                 timeout: float = 30.0, attempts: int = 4, backoff: float = 2.0,
                 retry_after_cap: float = 60.0, retry_status: Iterable[int] = DEFAULT_RETRY_STATUS,
                 min_interval: float = 0.0, transport: Callable[[Request], Response] | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 monotonic: Callable[[], float] = time.monotonic):
        self.base_url = base_url.rstrip("/")
        self.headers = {"Accept": "application/json", "User-Agent": "em-harness", **(headers or {})}
        self.timeout = timeout
        self.attempts = max(1, attempts)
        self.backoff = backoff
        self.retry_after_cap = retry_after_cap
        self.retry_status = frozenset(retry_status)
        self.min_interval = min_interval
        self.transport = transport or urllib_transport
        self.sleep = sleep
        self.monotonic = monotonic
        self._last_call: float | None = None

    def url(self, path: str, params: Params = None) -> str:
        base = path if path.startswith(("http://", "https://")) else f"{self.base_url}{path}"
        query = _encode(params)
        if not query:
            return base
        return f"{base}{'&' if '?' in base else '?'}{query}"

    def _pace(self) -> None:
        if self.min_interval <= 0:
            return
        now = self.monotonic()
        if self._last_call is not None and now - self._last_call < self.min_interval:
            self.sleep(self.min_interval - (now - self._last_call))
        self._last_call = self.monotonic()

    def _retryable(self, resp: Response) -> bool:
        if resp.status in self.retry_status:
            return True
        return resp.status == 403 and resp.header("retry-after") is not None

    def _pause(self, attempt: int, resp: Response | None) -> float:
        wait = self.backoff * 2 ** (attempt - 1)
        if resp is not None and resp.header("retry-after"):
            try:
                wait = float(resp.header("retry-after"))
            except ValueError:
                pass  # an HTTP-date form; keep the computed pause
        return max(0.0, min(wait, self.retry_after_cap))

    def request(self, method: str, path: str, *, params: Params = None, json: Any = None,
                data: bytes | None = None, headers: Mapping[str, str] | None = None,
                retry: bool = True) -> Response:
        url = self.url(path, params)
        hdrs = {**self.headers, **(headers or {})}
        body = data
        if json is not None:
            body = jsonlib.dumps(json).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        attempts = self.attempts if retry else 1
        for attempt in range(1, attempts + 1):
            self._pace()
            resp: Response | None = None
            try:
                resp = self.transport(Request(method, url, hdrs, body, self.timeout))
            except TransportError:
                if attempt == attempts:
                    raise
            else:
                if 200 <= resp.status < 300:
                    return resp
                if attempt == attempts or not self._retryable(resp):
                    raise HttpError(resp.status, safe_url(url), resp.body)
            self.sleep(self._pause(attempt, resp))
        raise AssertionError("unreachable")  # the loop always returns or raises

    def get(self, path: str, *, params: Params = None, **kw: Any) -> Any:
        return self.request("GET", path, params=params, **kw).json()

    def post(self, path: str, json: Any = None, **kw: Any) -> Any:
        return self.request("POST", path, json=json, **kw).json()

    def graphql(self, query: str, variables: Mapping[str, Any] | None = None, *, path: str = "") -> dict:
        is_mutation = query.lstrip().startswith("mutation")
        resp = self.request("POST", path, json={"query": query, "variables": dict(variables or {})},
                            retry=not is_mutation)
        body = resp.json() or {}
        if body.get("errors"):
            raise GraphQLError(f"GraphQL error: {jsonlib.dumps(body['errors'])[:300]}")
        return body.get("data") or {}


# ---------------------------------------------------------------- pagination


def paginate(fetch: Callable[[Any], tuple[list, Any]], *, start: Any = None,
             max_pages: int = MAX_PAGES, what: str = "results") -> list:
    """Call `fetch(token)` -> (items, next_token) until next_token is falsy.

    Raises PaginationLimit past `max_pages` rather than returning part of a list
    that a caller would read as complete.
    """
    out: list = []
    token = start
    for _ in range(max_pages):
        items, token = fetch(token)
        out.extend(items or [])
        if not token:
            return out
    raise PaginationLimit(f"{what}: more than {max_pages} pages; narrow the query or window")


def next_link(resp: Response) -> str | None:
    """The rel="next" URL from an RFC 8288 Link header, if any."""
    header = resp.header("link")
    if not header:
        return None
    for part in header.split(","):
        bits = [b.strip() for b in part.split(";")]
        if len(bits) > 1 and any(b.replace(" ", "") in ('rel="next"', "rel=next") for b in bits[1:]):
            return bits[0].strip("<>")
    return None


def link_pages(client: HttpClient, path: str, *, params: Params = None,
               max_pages: int = MAX_PAGES, what: str = "results") -> list:
    """Every item of a JSON-array listing that pages with Link headers."""
    def fetch(url: str | None):
        resp = client.request("GET", url or path, params=None if url else params)
        return resp.json() or [], next_link(resp)
    return paginate(fetch, max_pages=max_pages, what=what)


def graphql_pages(client: HttpClient, query: str, variables: Mapping[str, Any],
                  connection: Callable[[dict], dict | None], *, path: str = "",
                  max_pages: int = MAX_PAGES, what: str = "results") -> list:
    """Every node of a Relay-style connection. `connection(data)` picks it out of
    the response; the query takes an `$after` variable."""
    def fetch(after: str | None):
        data = client.graphql(query, {**variables, "after": after}, path=path)
        conn = connection(data) or {}
        info = conn.get("pageInfo") or {}
        return conn.get("nodes") or [], info.get("endCursor") if info.get("hasNextPage") else None
    return paginate(fetch, max_pages=max_pages, what=what)
