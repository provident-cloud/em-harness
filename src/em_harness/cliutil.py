"""Helpers shared by the `emh` subcommand modules."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

import yaml

from . import config as configmod
from . import home as homemod


def json_default(value: Any) -> Any:
    if isinstance(value, dt.datetime) and value.tzinfo is not None:
        return value.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    return str(value)


def dumps(value: Any) -> str:
    return json.dumps(value, indent=2, default=json_default, sort_keys=False)


def emit(value: Any, as_json: bool) -> None:
    if as_json:
        print(dumps(value))
    elif isinstance(value, (dict, list)):
        print(yaml.safe_dump(json.loads(dumps(value)), sort_keys=False).rstrip())
    elif value is None:
        print("null")
    else:
        print(value)


def table(rows: list[tuple]) -> None:
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip())


def err(msg: str) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)


def load_config(args: argparse.Namespace) -> configmod.Config | None:
    h = homemod.resolve(args.home)
    try:
        return configmod.load(h.config)
    except configmod.ConfigError as e:
        for msg in e.errors:
            err(msg)
        return None


@contextmanager
def open_store(args: argparse.Namespace, *, read_only: bool = False) -> Iterator[Any]:
    """The instance store, migrated when opened for writing. Raises SystemExit(1)
    with a message when there is no instance home."""
    from .storage import db

    h = homemod.resolve(args.home)
    if not h.root.exists():
        err(f"no instance home at {h.root}; run `emh init` first")
        raise SystemExit(1)
    if read_only and not h.db_path.exists():
        read_only = False  # create it rather than fail on a fresh home
    conn = db.connect(h.db_path, read_only=read_only)
    try:
        if not read_only:
            db.migrate(conn)
        yield conn
    finally:
        conn.close()


_UNITS = {"d": "days", "h": "hours", "m": "minutes", "w": "weeks"}


def _relative(text: str) -> timedelta | None:
    body = text.lstrip("+")
    if len(body) > 1 and body[-1] in _UNITS and body[:-1].isdigit():
        return timedelta(**{_UNITS[body[-1]]: int(body[:-1])})
    return None


def _absolute(text: str) -> datetime:
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def parse_since(text: str, now: datetime | None = None) -> datetime:
    """`7d`, `12h`, `30m`, `2w`, an ISO date or an ISO datetime -> aware UTC datetime in the past."""
    delta = _relative(text)
    if delta is not None:
        return (now or datetime.now(timezone.utc)) - delta
    return _absolute(text)


def parse_until(text: str, now: datetime | None = None) -> datetime:
    """Like parse_since, but a relative value counts forward: `30d` is 30 days from now."""
    delta = _relative(text)
    if delta is not None:
        return (now or datetime.now(timezone.utc)) + delta
    return _absolute(text)


def parse_as_of(text: str | None) -> datetime:
    return _absolute(text) if text else datetime.now(timezone.utc)
