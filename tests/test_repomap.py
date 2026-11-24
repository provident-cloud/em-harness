import json
from pathlib import Path

import pytest
import yaml

from em_harness import cli
from em_harness import home as homemod
from em_harness import repomap
from em_harness.config import schema
from em_harness.storage import db

ROLES = {"bug": "Bug", "operational": "operational", "tech_debt": "Tech Debt"}


@pytest.fixture
def repos(tmp_path):
    api = tmp_path / "src" / "acme-api"
    (api / ".claude" / "skills").mkdir(parents=True)
    (api / "AGENTS.md").write_text("x")
    raw = {"repos": {
        "acme-api": {"path": str(api), "match_projects": ["Public API*"], "match_labels": ["backend"],
                     "default_for_team": "ENG"},
        "acme-web": {"path": str(tmp_path / "src" / "acme-web"), "match_labels": ["frontend", "backend"],
                     "base_branch": "develop", "worktree_root": str(tmp_path / "wt")},
        "acme-ingest": {"path": "~/src/acme-ingest", "match_projects": ["query engine*"]},
    }}
    return schema.build(schema.Repos, raw)


def test_tiers_labels_then_project_then_team(repos):
    by_label = repomap.match(repos, repomap.Issue(key="OPS-1", labels=["Frontend"], project="Public API v2"))
    assert by_label["repo"] == "acme-web" and by_label["rule"] == "label:frontend"
    both = repomap.match(repos, repomap.Issue(key="OPS-2", labels=["backend"]))
    assert both["repo"] == "acme-api" and both["also_matched"] == ["acme-web"]
    assert both["exists"] and both["guidance"] == ["AGENTS.md", ".claude/skills"]
    by_project = repomap.match(repos, repomap.Issue(key="OPS-3", project="Query Engine rewrite"))
    assert by_project["repo"] == "acme-ingest" and by_project["path"].endswith("src/acme-ingest")
    assert not by_project["path"].startswith("~")
    by_team = repomap.match(repos, repomap.Issue(key="eng-42"))
    assert by_team["repo"] == "acme-api" and by_team["rule"] == "team:ENG" and by_team["team"] == "ENG"
    none = repomap.match(repos, repomap.Issue(key="OPS-9", labels=["docs"]))
    assert none["repo"] is None


def test_branch_names_and_paths(repos, tmp_path):
    issue = repomap.Issue(key="ENG-123", labels=["Bug"], title="Shard the billing queue: by region & zone!")
    p = repomap.plan(repos, "acme-api", issue, roles=ROLES)
    assert p["branch"] == "fix/ENG-123-shard-the-billing-queue-by-region"
    assert p["worktree"] == str(tmp_path / "src" / "acme-api.worktrees" / "eng-123")
    assert p["base"] == "main" and p["command"].startswith("git -C ") and "worktree add -b fix/ENG-123" in p["command"]
    web = repomap.plan(repos, "acme-web", repomap.Issue(key="ENG-7", labels=["operational"]), roles=ROLES)
    assert web["branch"] == "ops/ENG-7" and web["base"] == "develop" and web["worktree"] == str(tmp_path / "wt" / "eng-7")
    assert repomap.plan(repos, "acme-api", repomap.Issue(key="ENG-8"), roles=ROLES, kind="docs", slug="Fix README")[
        "branch"] == "docs/ENG-8-fix-readme"
    assert repomap.branch_type(["tech debt"], ROLES) == "chore" and repomap.branch_type([], ROLES) == "feat"
    with pytest.raises(repomap.RepoMapError, match="ENG-123"):
        repomap.plan(repos, "acme-api", repomap.Issue(key="nope"), roles=ROLES)
    with pytest.raises(repomap.RepoMapError, match="--type"):
        repomap.plan(repos, "acme-api", issue, roles=ROLES, kind="hotfix")
    with pytest.raises(repomap.RepoMapError, match="no repo"):
        repomap.plan(repos, "acme-mobile", issue, roles=ROLES)


def test_cli_reads_the_store(example_home, tmp_path, capsys):
    h = homemod.resolve(example_home)
    api = tmp_path / "checkouts" / "api"
    api.mkdir(parents=True)
    raw = yaml.safe_load((h.config / "repos.yaml").read_text())
    raw["repos"]["api"]["path"] = str(api)
    (h.config / "repos.yaml").write_text(yaml.safe_dump(raw))
    conn = db.connect(h.db_path)
    db.migrate(conn)
    conn.execute("INSERT INTO work_items (source, key, team_key, title, labels, project) VALUES "
                 "('linear', 'ENG-123', 'ENG', 'Retry failed webhooks', ['Bug', 'backend'], NULL)")
    conn.close()
    home = str(example_home)
    assert cli.main(["--home", home, "repo", "match", "ENG-123", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["repo"] == "api" and out["in_store"] and out["rule"] == "label:backend" and out["exists"]
    assert cli.main(["--home", home, "repo", "match", "--labels", "frontend"]) == 0
    assert capsys.readouterr().out.startswith("web ")
    assert cli.main(["--home", home, "repo", "match", "XYZ-1"]) == 3
    assert "not in the store" in capsys.readouterr().err
    assert cli.main(["--home", home, "worktree", "plan", "ENG-123", "--json"]) == 0
    p = json.loads(capsys.readouterr().out)
    assert p["branch"] == "fix/ENG-123-retry-failed-webhooks" and p["worktree"].endswith("api.worktrees/eng-123")
    assert not Path(p["worktree"]).exists()  # printed, never created
    assert cli.main(["--home", home, "worktree", "plan", "XYZ-1"]) == 3
    assert cli.main(["--home", home, "worktree", "plan", "XYZ-1", "--repo", "web", "--title", "Dark mode"]) == 0
    assert "feat/XYZ-1-dark-mode" in capsys.readouterr().out
