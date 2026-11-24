import json

import pytest

from em_harness import cli, doctor, home as homemod, secrets
from em_harness.collectors import CollectorContext, registry
from em_harness.config import load
from em_harness.identity import Identity
from em_harness.storage import db


def ok_resolve(ref, label=None):
    return "value"


def _by_name(checks):
    return {c.name: c for c in checks}


@pytest.fixture
def h(example_home):
    return homemod.resolve(example_home)


def _collect(h, names, **kw):
    cfg = load(h.config)
    ctx = CollectorContext(home=h, config=cfg, identity=Identity(cfg.harness))
    for c in registry.select(ctx, names):
        c.run(**kw)


def test_invalid_config_is_the_only_check(h):
    (h.config / "harness.yaml").write_text("schema_version: 1\n")
    [check] = doctor.run(h, resolve=ok_resolve)
    assert check.status == "fail" and "manager: required" in check.detail and "+1 more" in check.detail


def test_install_rows_survive_an_invalid_config(h):
    (h.config / "harness.yaml").write_text("schema_version: 1\n")
    checks = doctor.run(h, resolve=ok_resolve, install=lambda: [doctor.Check("emh on PATH", "warn", "not found")])
    assert [c.name for c in checks] == ["emh on PATH", "config"]


def test_fresh_home_without_store(h, fake_registry):
    checks = _by_name(doctor.run(h, resolve=ok_resolve))
    assert checks["config"].status == "ok"
    assert checks["store"].status == "fail" and "emh db init" in checks["store"].detail
    assert checks["credential sources.tracker.credential"].status == "ok"
    assert checks["credentials code"].detail.startswith("none configured")
    assert checks["collect fake_code"].status == "warn"
    assert "no collector installed for kind 'slack'" in checks["collect chat"].detail
    assert doctor.exit_code(list(checks.values())) == 1


def test_credential_failure_fails(h, fake_registry):
    def resolve(ref, label=None):
        if label == "sources.chat.credential":
            raise secrets.SecretError("password manager locked")
        return "v"

    checks = _by_name(doctor.run(h, resolve=resolve))
    assert checks["credential sources.chat.credential"].status == "fail"
    assert checks["credential sources.paging.credential"].status == "ok"


def test_freshness_states(h, fake_registry):
    from fake_collectors import review
    cli.main(["--home", str(h.root), "db", "init"])
    fake_registry.FakeCode.plan = {"api": [review("api", 1)]}
    fake_registry.FakeTracker.rows = []
    _collect(h, ["fake_code", "fake_tracker"])
    checks = _by_name(doctor.run(h, resolve=ok_resolve))
    assert checks["store"].status == "ok"
    assert checks["collect fake_code"].status == "ok" and "5 rows" in checks["collect fake_code"].detail
    assert checks["collect fake_tracker"].status == "ok"

    fake_registry.FakeCode.plan = {"api": [review("api", 1)], "web": RuntimeError("timeout")}
    _collect(h, ["fake_code"])
    check = _by_name(doctor.run(h, resolve=ok_resolve))["collect fake_code"]
    assert check.status == "warn" and "web: timeout" in check.detail

    fake_registry.FakeCode.plan = {}
    _collect(h, ["fake_code"])
    assert _by_name(doctor.run(h, resolve=ok_resolve))["collect fake_code"].status == "fail"


def test_stale_run_warns(h, fake_registry, monkeypatch):
    cli.main(["--home", str(h.root), "db", "init"])
    _collect(h, ["fake_tracker"])
    monkeypatch.setattr(fake_registry.FakeTracker, "max_age_minutes", -1)
    check = _by_name(doctor.run(h, resolve=ok_resolve))["collect fake_tracker"]
    assert check.status == "warn" and "stale" in check.detail


def test_behind_schema_fails(h, fake_registry):
    cli.main(["--home", str(h.root), "db", "init"])
    conn = db.connect(h.db_path)
    conn.execute("UPDATE schema_meta SET version = 0")
    conn.close()
    assert "emh db migrate" in _by_name(doctor.run(h, resolve=ok_resolve))["store"].detail


def test_for_skill_narrows_sources(h, fake_registry, example_raw):
    names = {c.name for c in doctor.run(h, "backlog-gardener", resolve=ok_resolve)}
    assert "credential sources.tracker.credential" in names
    assert not any("chat" in n or "paging" in n or "fake_code" in n for n in names)


def test_for_skill_warns_on_unconfigured_source(h, fake_registry, example_raw):
    from conftest import write_harness
    del example_raw["sources"]["paging"]
    write_harness(h.root, example_raw)
    check = _by_name(doctor.run(h, "radar", resolve=ok_resolve))["source paging"]
    assert check.status == "warn" and "radar skips" in check.detail


def test_unknown_skill(h):
    with pytest.raises(KeyError, match="unknown skill"):
        doctor.run(h, "astrology", resolve=ok_resolve)


def test_cli_doctor(h, fake_registry, monkeypatch, capsys):
    from em_harness import setup as setupmod

    monkeypatch.setattr(secrets, "resolve", ok_resolve)
    seen = []
    monkeypatch.setattr(setupmod, "doctor_rows",
                        lambda home, skill: seen.append(skill) or [doctor.Check("duckdb", "ok", "1.0")])
    assert cli.main(["--home", str(h.root), "doctor"]) == 1  # no store
    cli.main(["--home", str(h.root), "db", "init"])
    _collect(h, ["fake_tracker"])
    capsys.readouterr()
    assert cli.main(["--home", str(h.root), "doctor", "--for", "status-updates", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out[0]["name"] == "duckdb"  # install rows come before the config check
    assert {c["name"]: c["status"] for c in out} == {
        "duckdb": "ok", "config": "ok", "credential sources.tracker.credential": "ok", "store": "ok",
        "collect fake_tracker": "ok"}
    assert seen == [None, "status-updates"]
    assert cli.main(["--home", str(h.root), "doctor", "--for", "astrology"]) == 1
