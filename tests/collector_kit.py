"""Helpers for testing real collectors against a fake transport and a fixed clock."""
from __future__ import annotations

from datetime import datetime, timezone

import yaml

from em_harness import cli, home as homemod
from em_harness.collectors import CollectorContext, registry
from em_harness.config import load
from em_harness.identity import Identity
from em_harness.storage import db

from conftest import EXAMPLES, write_harness
from http_fake import FakeTransport

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)


def example_raw() -> dict:
    return yaml.safe_load((EXAMPLES / "harness.yaml").read_text())


def make_ctx(tmp_path, raw: dict | None = None, *, now: datetime = NOW, secrets: dict | None = None):
    """(context, fake transport) over a fresh home seeded with the example config,
    optionally replaced by `raw`. Credential references resolve to `secrets[ref]`
    or to a placeholder token."""
    home = tmp_path / "home"
    if not home.exists():
        assert cli.main(["--home", str(home), "init", "--example"]) == 0
    if raw is not None:
        write_harness(home, raw)
    h = homemod.resolve(str(home))
    cfg = load(h.config)
    fake = FakeTransport()
    table = secrets or {}
    ctx = CollectorContext(home=h, config=cfg, identity=Identity(cfg.harness),
                           secret=lambda ref, label=None: table.get(ref, "test-token"),
                           transport=fake, clock=lambda: now, sleep=lambda s: None)
    return ctx, fake


def collector(ctx, name: str):
    [c] = [c for c in registry.select(ctx, [name]) if c.name == name]
    return c


def q(ctx, sql: str, *params) -> list[dict]:
    conn = db.connect(ctx.home.db_path, read_only=True)
    try:
        cur = conn.execute(sql, list(params))
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()
