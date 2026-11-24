"""The shipped collectors, as the registry, `emh capabilities` and `emh doctor` see them."""
import json

import pytest

from em_harness import cli, doctor, home as homemod
from em_harness.collectors import registry
from em_harness.storage.db import CANONICAL_TABLES

from conftest import write_harness

SHIPPED = {
    ("code", "github"): "github",
    ("tracker", "linear"): "linear",
    ("tracker", "github_issues"): "github_issues",
    ("tracker", "jira"): "jira",
    ("paging", "pagerduty"): "pagerduty",
    ("chat", "slack"): "slack",
    ("observability", "datadog"): "datadog",
}


def test_every_shipped_kind_is_registered():
    got = {(c.section, c.kind): c.name for c in registry.all_classes()}
    assert got == SHIPPED


def test_example_config_has_no_unmatched_source(example_config):
    assert registry.unmatched(example_config) == []
    caps = registry.capabilities(example_config)
    assert all(caps[t] for t in CANONICAL_TABLES), {t: n for t, n in caps.items() if not n}
    assert caps["work_items"] == ["linear"] and caps["chat_messages"] == ["slack"]


@pytest.mark.parametrize("tracker", [
    {"kind": "github_issues", "repos": ["api"]},
    {"kind": "jira", "base_url": "https://acme.atlassian.net", "project": "ENG",
     "credential": "env:EXAMPLE_TOKEN", "account": "env:EXAMPLE_EMAIL"},
])
def test_tracker_kind_selects_its_collector(example_home, example_raw, tracker, capsys):
    example_raw["sources"]["tracker"] = tracker
    write_harness(example_home, example_raw)
    assert cli.main(["--home", str(example_home), "capabilities", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["tables"]["work_items"]["populated_by"] == [tracker["kind"]]
    assert out["unmatched_sources"] == []


def test_doctor_lists_each_enabled_collector(example_home):
    checks = {c.name: c for c in doctor.run(homemod.resolve(example_home), resolve=lambda ref, label=None: "x")}
    for name in ("github", "linear", "pagerduty", "slack", "datadog"):
        assert checks[f"collect {name}"].status == "warn"
        assert "never collected" in checks[f"collect {name}"].detail
    assert not any("no collector installed" in c.detail for c in checks.values())


def test_github_without_credential_uses_gh_login(example_config):
    from em_harness.collectors import CollectorContext
    from em_harness.identity import Identity
    ctx = CollectorContext(home=None, config=example_config, identity=Identity(example_config.harness))
    [gh] = registry.select(ctx, ["github"])
    assert gh.credential_refs() == [("sources.code.credential", "cmd:gh auth token")]


def test_doctor_checks_the_gh_login_fallback(example_home):
    asked = []
    def resolve(ref, label=None):
        asked.append((label, ref))
        return "x"
    checks = {c.name: c for c in doctor.run(homemod.resolve(example_home), resolve=resolve)}
    assert ("sources.code.credential", "cmd:gh auth token") in asked
    assert checks["credential sources.code.credential"].status == "ok"
