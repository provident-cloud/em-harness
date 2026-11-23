import subprocess

import pytest

from em_harness import leakcheck

# Samples are assembled from pieces so this file never contains a literal match.
SAMPLES = {
    "1password-ref": "token = " + "op:" + "//Vault/Item/field",
    "slack-token": "xo" + "xp-1234567890-abcdefghij",
    "slack-id": "channel " + "C0" + "ABCD1234",
    "github-token": "gh" + "p_" + "a" * 36,
    "aws-key": "AK" + "IA" + "ABCDEFGHIJKLMNOP",
    "home-path": "/Us" + "ers/jdoe/projects/thing",
    "email": "contact alice" + "@" + "corp.test now",
    "workspace-url": "see https://" + "corpco" + ".slack.com/archives",
}


@pytest.mark.parametrize("rule", sorted(SAMPLES))
def test_each_pattern_fires(rule):
    found = leakcheck.check_text("f.md", SAMPLES[rule])
    assert [f.rule for f in found] == [rule]


def test_example_domains_are_allowed():
    assert leakcheck.check_text("f.md", "write to someone" + "@" + "example.com") == []


def test_allow_mark_skips_line():
    line = SAMPLES["1password-ref"] + "  # " + leakcheck.ALLOW_MARK
    assert leakcheck.check_text("f.py", line) == []


def test_denylist_is_whole_word_and_case_insensitive():
    terms = ["Acme", "Jordan Smith"]
    hits = leakcheck.check_text("f.md", "met acme today\nacmetric is fine\nJORDAN SMITH said", terms)
    assert [(f.line, f.detail.lower()) for f in hits] == [(1, "acme"), (3, "jordan smith")]


@pytest.mark.parametrize("path", [
    "state/world.json", "plugin/data/intake/x.md", "memory/note.md",
    "store/harness.duckdb", "notes.jsonl",
])
def test_forbidden_paths(path):
    assert leakcheck.check_path(path)


@pytest.mark.parametrize("path", [
    "src/em_harness/home.py", "tests/fixtures/sample.jsonl", "docs/datastore.md",
])
def test_allowed_paths(path):
    assert leakcheck.check_path(path) == []


def test_denylist_word_boundaries_apply_to_every_term():
    # Regression: an ungrouped alternation applied the leading boundary to the first
    # term only, so "generic" matched a short name term.
    terms = ["Jordan Smith", "Acme", "Gen"]
    assert leakcheck.check_text("f.md", "a generic tool\nxacme and acmex\nGenerate", terms) == []


def test_load_denylist_skips_comments(tmp_path):
    p = tmp_path / "d.txt"
    p.write_text("# header\n\nAcme\n  Beta Corp  \n")
    assert leakcheck.load_denylist(p) == ["Acme", "Beta Corp"]
    assert leakcheck.load_denylist(tmp_path / "missing.txt") == []


def test_scan_staged_reads_index_not_worktree(tmp_path):
    def git(*a):
        subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q")
    (tmp_path / "a.md").write_text("mentions acme\n")
    git("add", "a.md")
    (tmp_path / "a.md").write_text("clean now\n")  # unstaged edit must not hide the staged leak
    found = leakcheck.scan(tmp_path, staged=True, terms=["acme"])
    assert [f.rule for f in found] == ["denylist"]


def test_legacy_group_channel_id_fires():
    assert [f.rule for f in leakcheck.check_text("f.md", "in " + "G" + "SDGB1FUH")] == ["slack-id"]


def test_placeholder_workspace_url_allowed():
    assert leakcheck.check_text("f.md", "https://" + "example" + ".slack.com/x and linear.app/" + "acme" + "/issue") == []


def test_tracker_api_host_is_not_a_workspace_url():
    host = "linear" + ".app/"
    assert leakcheck.check_text("f.py", f'URL = "https://api.{host}graphql"') == []
    assert leakcheck.check_text("f.md", f"https://{host}" + "corpco" + "/issue")[0].rule == "workspace-url"


def test_rule_kinds_plain_cs_re():
    rules = leakcheck.Rules(deny=["Acme", "cs:Bo", r"re:\bZZQ-\d+\b"])
    text = "ACME here\nshe said bob\nBo said\nsee ZZQ-12\nZZQ-x"
    hits = leakcheck.check_text("f.md", text, rules)
    assert [(f.line, f.detail) for f in hits] == [(1, "ACME"), (3, "Bo"), (4, "ZZQ-12")]


def test_watchlist_warns_but_does_not_block():
    rules = leakcheck.Rules(watch=["Lantern"])
    [f] = leakcheck.check_text("f.md", "a lantern view", rules)
    assert f.warn and f.rule == "watchlist"


def test_identity_allowed_only_in_identity_files():
    rules = leakcheck.Rules(deny=["Jordan Smith"], identity=["Jordan Smith"])
    assert leakcheck.check_text("LICENSE", "Copyright Jordan Smith", rules) == []
    assert leakcheck.check_text("README.md", "by Jordan Smith", rules)


def test_load_rules(tmp_path):
    (tmp_path / "denylist.txt").write_text("# c\nAcme\ncs:Bo\n")
    (tmp_path / "watchlist.txt").write_text("Lantern\n")
    r = leakcheck.load_rules(tmp_path)
    assert (r.deny, r.watch, r.identity) == (["Acme", "cs:Bo"], ["Lantern"], [])


def test_scan_message_ignores_comment_lines():
    rules = leakcheck.Rules(deny=["acme"])
    assert leakcheck.scan_message("# acme in a git comment\nclean subject", rules) == []
    assert leakcheck.scan_message("fix acme bug", rules)


def _repo(tmp_path, name="Jordan Smith", email="jordan" + "@" + "example.com"):
    def git(*a):
        subprocess.run(["git", "-c", f"user.name={name}", "-c", f"user.email={email}", *a],
                       cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    return git


def test_scan_history_finds_deleted_blob_and_message(tmp_path):
    git = _repo(tmp_path)
    (tmp_path / "a.md").write_text("mentions acme\n")
    git("add", "a.md"); git("commit", "-qm", "first")
    (tmp_path / "a.md").write_text("clean\n")
    git("add", "a.md"); git("commit", "-qm", "scrub acme")
    rules = leakcheck.Rules(deny=["acme"], identity=["Jordan Smith", "jordan" + "@" + "example.com"])
    found = leakcheck.scan_history(tmp_path, rules)
    assert {f.rule for f in found} == {"denylist"}
    assert any(f.path.startswith("a.md@") for f in found)
    assert any(f.path.startswith("commit ") for f in found)


def test_scan_history_flags_unknown_author(tmp_path):
    git = _repo(tmp_path, name="Someone Else")
    (tmp_path / "a.md").write_text("ok\n")
    git("add", "a.md"); git("commit", "-qm", "first")
    rules = leakcheck.Rules(identity=["Jordan Smith"])
    assert {f.rule for f in leakcheck.scan_history(tmp_path, rules)} == {"identity"}
