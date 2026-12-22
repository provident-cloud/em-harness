import json

import pytest
import yaml

from em_harness import cli, config
from em_harness.config import schema

from conftest import EXAMPLES, write_harness


def _errors(tmp_path, raw, groups=None):
    write_harness(tmp_path, raw)
    if groups is not None:
        (tmp_path / "config" / "groups.yaml").write_text(yaml.safe_dump(groups))
    errors, _ = config.validate(tmp_path / "config")
    return errors


def test_examples_are_valid(example_config):
    assert example_config.warnings == []
    assert [m.id for m in example_config.harness.team.active_members()] == ["alice", "bob", "carol", "erin"]
    assert example_config.harness.sources.tracker.team_key == "ENG"


def test_minimal_config_needs_only_three_keys(tmp_path):
    raw = {"schema_version": 1, "manager": {"id": "dana", "display": "Dana"}, "team": {"name": "T"}}
    write_harness(tmp_path, raw)
    cfg = config.load(tmp_path / "config")
    assert cfg.harness.sources.configured() == {}
    assert cfg.groups.groups == [] and cfg.repos.repos == {}
    assert [f.key for f in cfg.harness.scoring.radar.forces][0] == "strategic"


def test_missing_required_sections(tmp_path):
    assert _errors(tmp_path, {"schema_version": 1}) == [
        "harness.yaml: manager: required", "harness.yaml: team: required"]


def test_type_error_has_precise_path(tmp_path, example_raw):
    example_raw["team"]["members"][2]["handles"]["github"] = 123
    assert _errors(tmp_path, example_raw) == [
        "harness.yaml: team.members[2].handles.github: expected string, got integer"]


def test_all_errors_reported_in_one_pass(tmp_path, example_raw):
    example_raw["team"]["members"][0]["active"] = "yes"
    example_raw["sources"]["chat"]["channels"][1]["scope"] = "secret"
    example_raw["cadence"]["rituals"][0]["time"] = "25:00"
    example_raw["bogus"] = 1
    errs = _errors(tmp_path, example_raw)
    assert "harness.yaml: bogus: unknown key" in errs
    assert "harness.yaml: team.members[0].active: expected boolean, got string" in errs
    assert any(e.startswith("harness.yaml: sources.chat.channels[1].scope: expected one of") for e in errs)
    assert "harness.yaml: cadence.rituals[0].time: expected HH:MM (24h), got '25:00'" in errs


@pytest.mark.parametrize("mutate, expected", [
    (lambda r: r.update(schema_version=2), "schema_version: unsupported version 2"),
    (lambda r: r["team"]["members"][1].update(id="alice"), "team.members[1].id: duplicate id 'alice'"),
    (lambda r: r["team"]["members"][0].update(id="Alice A"), "team.members[0].id: 'Alice A' is not a valid id"),
    (lambda r: r["team"]["members"][0].update(active=False), "team.members[0].left_on: required when active is false"),
    (lambda r: r["sources"]["tracker"].pop("team_key"), "sources.tracker.team_key: required for kind 'linear'"),
    (lambda r: r["sources"]["tracker"].update(kind="jira"), "sources.tracker.base_url: required for kind 'jira'"),
    (lambda r: r["sources"]["code"].update(repos=[]), "sources.code.repos: list at least one repository"),
    (lambda r: r["sources"]["chat"]["channels"][1].update(key="team"), "sources.chat.channels[1].key: duplicate key 'team'"),
    (lambda r: r["sources"]["tracker"].update(credential="hunter2"), "sources.tracker.credential: expected a credential reference"),
    (lambda r: r["sources"]["paging"]["noise_rules"][0].update(match="("), "sources.paging.noise_rules[0].match: invalid regex"),
    (lambda r: r["cadence"].update(timezone="Mars/Olympus"), "cadence.timezone: unknown time zone"),
    (lambda r: r["publish"]["targets"][0].update(channel_key="nope"), "publish.targets[0].channel_key: no chat channel with key 'nope'"),
    (lambda r: r["scoring"]["radar"]["tiers"].reverse(), "scoring.radar.tiers: tiers must be in descending min_score order"),
    (lambda r: r["team"]["members"][4].update(left_on="someday"), "team.members[4].left_on: expected date"),
    (lambda r: r.update(principles=[{"id": "p", "title": "T", "rule": "R", "applies_to": ["nope"]}]),
     "principles[0].applies_to[0]: unknown context 'nope'"),
    (lambda r: r.update(principles=[{"id": "p", "title": "T", "rule": "R"}, {"id": "p", "title": "U", "rule": "S"}]),
     "principles[1].id: duplicate id 'p'"),
    (lambda r: r.update(principles=[{"id": "p", "title": "T"}]), "principles[0].rule: required"),
])
def test_validation_rules(tmp_path, example_raw, mutate, expected):
    mutate(example_raw)
    errs = _errors(tmp_path, example_raw)
    assert any(expected in e for e in errs), errs


def test_invalid_yaml_reports_line(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "harness.yaml").write_text("schema_version: 1\nteam: [unclosed\n")
    [err] = config.validate(tmp_path / "config")[0]
    assert err.startswith("harness.yaml: line") and "invalid YAML" in err


def test_missing_harness_file(tmp_path):
    [err] = config.validate(tmp_path)[0]
    assert "harness.yaml: not found" in err


def test_group_refs_must_be_roster_ids(tmp_path, example_raw):
    groups = yaml.safe_load((EXAMPLES / "groups.yaml").read_text())
    groups["groups"][0]["members"].append("zed")
    errs = _errors(tmp_path, example_raw, groups)
    assert errs == ["groups.yaml: groups[0].members[2]: 'zed' is not a roster id in harness.yaml"]


def test_former_member_in_group_warns(tmp_path, example_raw):
    groups = yaml.safe_load((EXAMPLES / "groups.yaml").read_text())
    groups["groups"][1]["members"].append("frank")
    write_harness(tmp_path, example_raw)
    (tmp_path / "config" / "groups.yaml").write_text(yaml.safe_dump(groups))
    errors, warnings = config.validate(tmp_path / "config")
    assert errors == []
    assert warnings == ["groups.yaml: groups[1].members[1]: 'frank' is a former member (left 2026-01-15)"]


def test_quarter_order(tmp_path, example_raw):
    groups = {"quarter": {"start": "2026-03-31", "end": "2026-01-01"}}
    assert _errors(tmp_path, example_raw, groups) == ["groups.yaml: quarter.end: must be after start"]


def test_get_dotted_keys(example_config):
    assert config.get(example_config, "team.members.alice.handles.github") == "alice-a"
    assert config.get(example_config, "team.members[1].id") == "bob"
    assert config.get(example_config, "team.members.1.id") == "bob"
    assert config.get(example_config, "sources.chat.channels.alerts.scope") == "members"
    assert config.get(example_config, "groups.quarter.start") == "2026-01-01"
    assert config.get(example_config, "repos.repos.web.match_labels") == ["frontend"]
    with pytest.raises(KeyError, match="team.members.zed"):
        config.get(example_config, "team.members.zed.id")


def test_secret_refs_lists_every_credential(example_config):
    paths = [p for p, _ in config.secret_refs(example_config.harness)]
    assert paths == ["sources.tracker.credential", "sources.chat.credential", "sources.paging.credential",
                     "sources.observability.api_key", "sources.observability.app_key"]


def test_build_union_and_dict_errors():
    errs = schema.Errors()
    schema.build(schema.Repos, {"repos": {"api": {"match_labels": "frontend"}}}, "", errs)
    assert errs == ["repos.api.match_labels: expected list, got string"]


# ---------------------------------------------------------------- CLI


def test_init_example_never_overwrites(tmp_path, capsys):
    home = tmp_path / "h"
    assert cli.main(["--home", str(home), "init", "--example"]) == 0
    (home / "config" / "harness.yaml").write_text("mine")
    assert cli.main(["--home", str(home), "init", "--example"]) == 0
    assert (home / "config" / "harness.yaml").read_text() == "mine"
    assert "kept" in capsys.readouterr().out


def test_cli_validate(example_home, capsys):
    assert cli.main(["--home", str(example_home), "config", "validate"]) == 0
    (example_home / "config" / "harness.yaml").write_text("schema_version: 1\n")
    assert cli.main(["--home", str(example_home), "config", "validate"]) == 1
    assert "harness.yaml: manager: required" in capsys.readouterr().err


def test_cli_get(example_home, capsys):
    assert cli.main(["--home", str(example_home), "config", "get", "sources.code.org"]) == 0
    assert capsys.readouterr().out.strip() == "acme"
    assert cli.main(["--home", str(example_home), "config", "get", "sources.code.repos", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == ["api", "web", "ingest", "infra"]
    assert cli.main(["--home", str(example_home), "config", "get", "nope.key"]) == 1


def test_cli_roster(example_home, capsys):
    assert cli.main(["--home", str(example_home), "roster", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["manager"]["id"] == "dana"
    assert [m["id"] for m in out["members"]] == ["alice", "bob", "carol", "erin"]
    assert cli.main(["--home", str(example_home), "roster", "--all"]) == 0
    text = capsys.readouterr().out
    assert "frank" in text and "left 2026-01-15" in text


def test_github_issues_tracker_rules(tmp_path, example_raw):
    example_raw["sources"]["tracker"] = {"kind": "github_issues", "repos": ["api"], "priority_labels": {"sev1": 9}}
    del example_raw["sources"]["code"]
    errs = _errors(tmp_path, example_raw)
    assert "harness.yaml: sources.tracker.priority_labels.sev1: expected 0 (none) to 4 (low)" in errs
    example_raw["sources"]["tracker"]["priority_labels"] = {"sev1": 1}
    errs = _errors(tmp_path, example_raw)
    assert any(e.startswith("harness.yaml: sources.tracker.repos[0]: write owner/name") for e in errs)
    example_raw["sources"]["tracker"] = {"kind": "github_issues", "repos": ["acme/api"],
                                         "state_labels": {"wip": "in_progress"}}
    assert _errors(tmp_path, example_raw) == []


def test_principle_skills_match_context_command():
    from em_harness.commands import context
    assert context.SKILLS == schema.CONTEXT_SKILLS
