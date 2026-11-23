import json

import pytest

from em_harness import cli, home as homemod
from em_harness.collectors import Collector, CollectorContext, registry
from em_harness.config import load
from em_harness.identity import Identity
from em_harness.storage import db

from conftest import write_harness


@pytest.fixture
def ctx(example_home, fake_registry):
    h = homemod.resolve(example_home)
    cfg = load(h.config)
    return CollectorContext(home=h, config=cfg, identity=Identity(cfg.harness))


def _code(ctx):
    [c] = registry.select(ctx, ["fake_code"])
    return c


def _q(ctx, sql, *params):
    conn = db.connect(ctx.home.db_path, read_only=True)
    try:
        return conn.execute(sql, list(params)).fetchall()
    finally:
        conn.close()


def _reviews(ctx):
    return _q(ctx, "SELECT repo, number FROM code_reviews ORDER BY repo, number")


def _runs(ctx):
    return _q(ctx, "SELECT unit, status, rows FROM ingest_runs WHERE source = 'fake_code' ORDER BY finished_at, unit")


def test_ok_run_loads_rows_and_provenance(ctx, fake_registry):
    from fake_collectors import review
    fake_registry.FakeCode.plan = {"api": [review("api", 1), review("api", 2)], "web": [review("web", 7, "carolc")]}
    res = _code(ctx).run()
    assert (res.status, res.rows) == ("ok", 7)  # 3 reviews + 4 metric points
    assert _reviews(ctx) == [("api", 1), ("api", 2), ("web", 7)]
    assert _q(ctx, "SELECT DISTINCT source FROM code_reviews") == [("fake_code",)]
    assert _q(ctx, "SELECT count(*) FROM code_reviews WHERE ingested_at IS NULL") == [(0,)]
    assert _q(ctx, "SELECT author_id FROM code_reviews WHERE repo = 'web'") == [("carol",)]
    assert _q(ctx, "SELECT requested_reviewers FROM code_reviews LIMIT 1") == [(["bobbrown"],)]
    assert json.loads(_q(ctx, "SELECT dims_json FROM metric_points WHERE value = 2")[0][0]) == {"repo": "api"}
    assert ("*", "ok", 7) in _runs(ctx)
    assert {u for u, _, _ in _runs(ctx)} == {"api", "web", "ingest", "infra", "*"}


def test_lock_not_held_while_fetching(ctx, fake_registry, monkeypatch):
    open_now = []
    real = db.connect

    class Tracked:
        def __init__(self, c):
            self._c = c
            open_now.append(self)

        def close(self):
            open_now.remove(self)
            self._c.close()

        def __getattr__(self, name):
            return getattr(self._c, name)

    monkeypatch.setattr(db, "connect", lambda *a, **k: Tracked(real(*a, **k)))
    during = []
    fake_registry.FakeCode.on_fetch = lambda: during.append(len(open_now))
    assert _code(ctx).run().status == "ok"
    assert during == [0, 0, 0, 0] and open_now == []


def test_partial_keeps_failed_units_previous_rows(ctx, fake_registry):
    from fake_collectors import review
    fc = fake_registry.FakeCode
    fc.plan = {"api": [review("api", 1)], "web": [review("web", 7)]}
    _code(ctx).run()
    fc.plan = {"api": [review("api", 2)], "web": RuntimeError("rate limited")}
    res = _code(ctx).run()
    assert res.status == "partial"
    assert "web: rate limited" in res.summary()
    assert _reviews(ctx) == [("api", 2), ("web", 7)]  # web kept, api replaced
    overall = _q(ctx, "SELECT status, error FROM ingest_runs WHERE unit = '*' ORDER BY finished_at DESC LIMIT 1")
    assert overall == [("partial", "web: rate limited")]
    assert _q(ctx, "SELECT status, error FROM ingest_runs WHERE unit = 'web' AND status = 'error'") == [("error", "rate limited")]


def test_all_units_failing_writes_nothing(ctx, fake_registry):
    from fake_collectors import review
    fc = fake_registry.FakeCode
    fc.plan = {"api": [review("api", 1)]}
    _code(ctx).run()
    fc.plan = {r: RuntimeError("tls") for r in ("api", "web", "ingest", "infra")}
    res = _code(ctx).run()
    assert res.status == "error" and res.error == "every unit failed; nothing written"
    assert _reviews(ctx) == [("api", 1)]
    assert _q(ctx, "SELECT status FROM latest_runs WHERE source = 'fake_code'") == [("error",)]


def test_empty_snapshot_is_refused_then_forced(ctx, fake_registry):
    from fake_collectors import review
    fc = fake_registry.FakeCode
    fc.plan = {"api": [review("api", 1)]}
    _code(ctx).run()
    fc.plan = {}
    res = _code(ctx).run()
    assert res.status == "error" and "refusing to replace 1 code_reviews row(s) with 0" in res.error
    assert _reviews(ctx) == [("api", 1)]
    # the refused run rolled back its appends too
    assert _q(ctx, "SELECT count(*) FROM metric_points") == [(4,)]
    assert _code(ctx).run(force=True).status == "ok"
    assert _reviews(ctx) == []


def test_empty_ok_table_may_empty_on_clean_run(ctx, fake_registry):
    fake_registry.FakeTracker.rows = [{"source_id": "1", "key": "ENG-1", "title": "t"}]
    [t] = registry.select(ctx, ["tracker"])
    assert t.run().status == "ok"
    fake_registry.FakeTracker.rows = []
    assert t.run().status == "ok"
    assert _q(ctx, "SELECT count(*) FROM work_items") == [(0,)]


def test_snapshot_replaces_only_its_own_source(ctx, fake_registry):
    from fake_collectors import review
    conn = db.connect(ctx.home.db_path)
    db.migrate(conn)
    conn.execute("INSERT INTO code_reviews (source, repo, number) VALUES ('other', 'x', 1)")
    conn.close()
    fake_registry.FakeCode.plan = {"api": [review("api", 1)]}
    _code(ctx).run()
    assert _reviews(ctx) == [("api", 1), ("x", 1)]


def test_cursors_advance_and_since_overrides(ctx, fake_registry):
    fc = fake_registry.FakeCode
    _code(ctx).run(force=True)
    _code(ctx).run(force=True)
    assert fc.seen[4] == ("api", None, "cur-api")
    from fake_collectors import T0
    _code(ctx).run(since=T0, force=True)
    assert fc.seen[8] == ("api", T0, None)


def test_bad_rows_roll_back_and_record_error(ctx, fake_registry):
    from fake_collectors import review
    fc = fake_registry.FakeCode
    fc.plan = {"api": [review("api", 1)]}
    _code(ctx).run()
    bad = review("api", 2)
    bad["no_such_column"] = 1
    fc.plan = {"api": [bad]}
    res = _code(ctx).run()
    assert res.status == "error" and "no column(s) no_such_column" in res.error
    assert _reviews(ctx) == [("api", 1)]


def test_dry_run_writes_nothing(ctx, fake_registry):
    from fake_collectors import review
    fake_registry.FakeCode.plan = {"api": [review("api", 1)]}
    res = _code(ctx).run(dry_run=True)
    assert res.dry_run and res.status == "ok" and res.table_rows["code_reviews"] == 1
    assert not ctx.home.db_path.exists()


# ---------------------------------------------------------------- registry


def test_register_rejects_bad_collectors(fake_registry):
    class NoTables(Collector):
        name, section, kind = "x", "code", "github"

    class Weird(Collector):
        name, section, kind, tables = "y", "code", "github", {"not_a_table": "append"}

    class Dup(Collector):
        name, section, kind, tables = "fake_code", "code", "github", {"code_merged": "append"}

    for cls, msg in ((NoTables, "must set"), (Weird, "non-canonical"), (Dup, "already registered")):
        with pytest.raises(TypeError, match=msg):
            registry.register(cls)


def test_enabled_only_when_configured(example_home, example_raw, fake_registry):
    del example_raw["sources"]["code"]
    del example_raw["sources"]["tracker"]["team_key"]
    example_raw["sources"]["tracker"]["kind"] = "github_issues"
    example_raw["sources"]["tracker"]["repos"] = ["api"]
    write_harness(example_home, example_raw)
    cfg = load(example_home / "config")
    assert registry.enabled(cfg) == []
    assert ("tracker", "github_issues") in registry.unmatched(cfg)
    caps = registry.capabilities(cfg)
    assert caps["code_reviews"] == [] and caps["work_items"] == []


def test_select_by_name_section_or_kind(ctx):
    assert [c.name for c in registry.select(ctx, ["code"])] == ["fake_code"]
    assert [c.name for c in registry.select(ctx, ["linear", "fake_code"])] == ["fake_tracker", "fake_code"]
    assert len(registry.select(ctx)) == 2
    with pytest.raises(KeyError, match="nope"):
        registry.select(ctx, ["nope"])


def test_capabilities(ctx):
    caps = registry.capabilities(ctx.config)
    assert caps["code_reviews"] == ["fake_code"] and caps["work_items"] == ["fake_tracker"]
    assert caps["pages"] == []


# ---------------------------------------------------------------- CLI


def test_cli_collect_exit_codes(example_home, fake_registry, monkeypatch, capsys):
    from fake_collectors import review
    from em_harness import secrets
    monkeypatch.setattr(secrets, "resolve", lambda ref, label=None: "x")
    base = ["--home", str(example_home), "collect"]
    fake_registry.FakeCode.plan = {"api": [review("api", 1)]}
    assert cli.main(base + ["code"]) == 0
    fake_registry.FakeCode.plan = {"api": [review("api", 1)], "web": RuntimeError("down")}
    assert cli.main(base + ["code"]) == 2
    fake_registry.FakeCode.plan = {}
    assert cli.main(base + ["code"]) == 1
    assert cli.main(base + ["nope"]) == 1
    assert cli.main(base + ["--since", "yesterday"]) == 1
    out = capsys.readouterr().out
    assert "[fake_code] partial" in out and "[fake_code] error" in out


def test_cli_collect_stops_on_unresolvable_credential(example_home, fake_registry, monkeypatch, capsys):
    from em_harness import secrets

    def fail(ref, label=None):
        raise secrets.SecretError(f"not resolvable for {label}")

    monkeypatch.setattr(secrets, "resolve", fail)
    assert cli.main(["--home", str(example_home), "collect"]) == 1
    assert "sources.tracker.credential" in capsys.readouterr().err
    assert fake_registry.FakeCode.seen == []  # nothing fetched before credentials resolve


def test_cli_capabilities_json(example_home, fake_registry, capsys):
    assert cli.main(["--home", str(example_home), "capabilities", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["tables"]["code_reviews"] == {"populated_by": ["fake_code"], "available": True, "rows": None}
    assert {"section": "chat", "kind": "slack"} in out["unmatched_sources"]


@pytest.mark.parametrize("text, ok", [("7d", True), ("12h", True), ("30m", True), ("2026-01-05", True),
                                      ("2026-01-05T08:00:00-06:00", True), ("soon", False)])
def test_parse_since(text, ok):
    if ok:
        assert cli.parse_since(text).tzinfo is not None
    else:
        with pytest.raises(ValueError):
            cli.parse_since(text)


@pytest.fixture
def split(ctx, fake_registry, monkeypatch):
    fc = fake_registry
    monkeypatch.setattr(fc.FakeSplit, "plan", {})
    monkeypatch.setattr(fc.FakeSplit, "previous", [])
    registry.register(fc.FakeSplit)
    [c] = registry.select(ctx, ["fake_split"])
    return fc.FakeSplit, c


def test_partial_leaves_tables_only_failed_units_feed(ctx, split):
    cls, c = split
    cls.plan = {"items": [{"source_id": "1", "key": "ENG-1"}], "cycles": [{"source_id": "c7", "number": 7}]}
    assert c.run().status == "ok"
    cls.plan = {"items": RuntimeError("down"), "cycles": [{"source_id": "c8", "number": 8}]}
    assert c.run().status == "partial"
    assert _q(ctx, "SELECT key FROM work_items") == [("ENG-1",)]  # kept, not refused, not emptied
    assert _q(ctx, "SELECT number FROM work_cycles") == [(8,)]


def test_list_unit_column_scopes_partial_replace(ctx, split):
    cls, c = split
    cls.plan = {"api": [{"source_id": "p1", "name": "old api", "team_keys": ["api"]}],
                "web": [{"source_id": "p2", "name": "old web", "team_keys": ["web"]}]}
    assert c.run().status == "ok"
    cls.plan = {"api": [{"source_id": "p1", "name": "new api", "team_keys": ["api"]}], "web": RuntimeError("down")}
    assert c.run().status == "partial"
    assert _q(ctx, "SELECT name FROM projects ORDER BY name") == [("new api",), ("old web",)]


def test_read_previous_sees_the_store_before_fetch(ctx, split):
    cls, c = split
    cls.plan = {"items": [{"source_id": "1", "key": "ENG-1"}]}
    c.run()
    c.run(dry_run=True)
    assert cls.previous == [0, 1]
