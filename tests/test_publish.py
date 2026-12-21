"""`emh publish`: checks, canvas transform, file publish, canvas plan and its apply."""
import json

import pytest

from em_harness import cli, home as homemod, publish as pub
from em_harness.collectors.http import HttpClient
from em_harness.commands import plans as plans_cmd
from em_harness.context.team_weekly import BLOG_SECTIONS
from em_harness.storage import db
from em_harness import snapshots

from http_fake import FakeTransport

AS_OF = "2026-03-13T16:00:00Z"   # Friday of 2026-W11


def blog(themes=3, filler=260):
    body = ["# Acme Platform weekly", ""]
    para = " ".join(["word"] * filler)
    for s in BLOG_SECTIONS:
        body += [f"## {s}", "", para, ""]
        if s == "What Shipped":
            for i in range(themes):
                body += [f"### Theme {i + 1}", "", "Shipped a thing. **Customer impact:** faster exports.", ""]
            body += ["### Also This Week", "", "Smaller fixes.", ""]
        if s == "Scoreboard":
            body += ["```", "feat  ████████████  6", "fix   ████  2", "```", ""]
    return "\n".join(body)


def test_check_accepts_a_well_formed_blog():
    findings = pub.check(blog(), sections=BLOG_SECTIONS, max_themes=4)
    assert [f.level for f in findings] == ["warn", "warn"]   # title line, fenced chart
    assert "title" in findings[0].message and "code fence" in findings[1].message


def test_check_errors():
    text = blog(themes=5).replace("## Shoutouts", "## Kudos Corner") + "\n#### too deep\n[DATA NEEDED]\n"
    msgs = [f.message for f in pub.check(text, sections=BLOG_SECTIONS, max_themes=4) if f.level == "error"]
    assert any("missing Shoutouts" in m and "unexpected Kudos Corner" in m for m in msgs)
    assert any("5 themes" in m for m in msgs)
    long_msgs = [f.message for f in pub.check(blog(filler=500), sections=BLOG_SECTIONS) if f.level == "error"]
    assert any("over the 3200-word limit" in m for m in long_msgs)


def test_canvas_markdown():
    out = pub.canvas_markdown(blog() + "\n#### Deep\n“quoted” it’s\n```\ncode()\n```\n")
    assert not out.startswith("# ") and out.startswith("## The Headline")
    assert "### Deep" in out and '"quoted" it\'s' in out
    assert "```\nfeat" not in out and "feat  ████████████  6" in out
    assert "```\ncode()\n```" in out   # real code stays fenced


def test_default_title():
    assert pub.default_title("Acme Platform", "2026-W11") == "Acme Platform — Week of 03/09"


@pytest.fixture
def report(tmp_path):
    p = tmp_path / "blog.md"
    p.write_text(blog())
    return p


def run(home, *argv):
    return cli.main(["--home", str(home), "publish", *argv, "--as-of", AS_OF])


def test_check_only_writes_nothing(example_home, report, capsys):
    assert run(example_home, str(report), "--check") == 0
    assert "0 error(s), 2 warning(s)" in capsys.readouterr().out
    h = homemod.resolve(str(example_home))
    assert not (h.data / "reports").exists()


def test_publish_to_file_saves_report_and_snapshot(example_home, report, capsys):
    assert run(example_home, str(report), "--to", "file", "--draft") == 0
    h = homemod.resolve(str(example_home))
    out_dir = h.data / "reports" / "notes" / "weekly"     # the example's file target, under data/reports
    assert (out_dir / "2026-W11-draft.md").exists()
    capsys.readouterr()
    assert run(example_home, str(report), "--to", "file", "--json") == 0
    assert json.loads(capsys.readouterr().out)["path"].endswith("2026-W11.md")
    conn = db.connect(h.db_path, read_only=True)
    snap = snapshots.load(conn, "2026-W11")
    conn.close()
    assert snap["published"] is True and snap["published_via"] == "file"
    assert snap["published_file"].endswith("2026-W11.md") and snap["published_title"].endswith("Week of 03/09")


def test_errors_block_publish_unless_forced(example_home, tmp_path, capsys):
    bad = tmp_path / "bad.md"
    bad.write_text(blog(themes=6))
    assert run(example_home, str(bad), "--to", "file") == 1
    assert "nothing was published" in capsys.readouterr().err
    assert run(example_home, str(bad), "--to", "file", "--force") == 0


def test_canvas_becomes_a_plan_and_applies_after_approval(example_home, report, monkeypatch, capsys):
    assert run(example_home, str(report), "--to", "slack-canvas", "--json") == 0
    res = json.loads(capsys.readouterr().out)
    assert res["channel"] == "team" and res["plan"]
    plan = json.loads(open(res["plan_path"]).read())
    (item,) = plan["items"]
    assert item["action"] == "chat_canvas" and item["provenance"]["derived_from_untrusted_text"] is True
    assert item["params"]["body"].startswith("## The Headline")

    fake = FakeTransport()
    fake.add("POST", "/canvases.create", {"ok": True, "canvas_id": "F123"})
    from em_harness import config
    cfg = config.load(homemod.resolve(str(example_home)).config)
    monkeypatch.setattr(plans_cmd, "make_chat_writer", lambda args, cfg_, dry_run=False: pub.ChatWriter(
        HttpClient("https://slack.com/api", transport=fake, sleep=lambda s: None), cfg=cfg, dry_run=dry_run))
    monkeypatch.setattr(plans_cmd, "make_writer", lambda *a, **k: pytest.fail("no tracker writer needed"))

    home = ["--home", str(example_home)]
    # untrusted: a blanket approve skips it; applying unapproved sends nothing
    assert cli.main([*home, "plan", "approve", res["plan"], "--as-of", AS_OF]) == 0
    assert cli.main([*home, "apply", res["plan"], "--as-of", AS_OF]) == 0
    assert fake.calls("/canvases.create") == []
    assert cli.main([*home, "plan", "approve", res["plan"], "--items", "i1", "--as-of", AS_OF]) == 0
    assert cli.main([*home, "apply", res["plan"], "--as-of", AS_OF]) == 0
    (sent,) = fake.calls("/canvases.create")
    assert sent.json["channel_id"] == "CEXAMPLE001" and sent.json["document_content"]["type"] == "markdown"
    assert cli.main([*home, "apply", res["plan"], "--as-of", AS_OF]) == 0
    assert len(fake.calls("/canvases.create")) == 1     # never sent twice


def test_canvas_refuses_a_forbidden_scope(example_home, example_raw, report, capsys):
    from conftest import write_harness
    example_raw["sources"]["chat"]["channels"][0]["scope"] = "stealth"
    write_harness(example_home, example_raw)
    assert run(example_home, str(report), "--to", "slack-canvas") == 1
    assert "never_publish_scopes" in capsys.readouterr().err


@pytest.mark.parametrize("flags, drop_targets", [(["--no-channel"], False), ([], True)])
def test_canvas_without_a_channel(example_home, example_raw, report, monkeypatch, capsys, flags, drop_targets):
    from conftest import write_harness
    if drop_targets:
        example_raw["publish"]["targets"] = [t for t in example_raw["publish"]["targets"] if t["kind"] != "chat"]
        write_harness(example_home, example_raw)
    assert run(example_home, str(report), "--to", "slack-canvas", "--json", *flags) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["channel"] is None
    (item,) = json.loads(open(res["plan_path"]).read())["items"]
    assert item["target"] == pub.NO_CHANNEL

    fake = FakeTransport()
    fake.add("POST", "/canvases.create", {"ok": True, "canvas_id": "F123"})
    _fake_chat(example_home, monkeypatch, fake)
    home = ["--home", str(example_home)]
    assert cli.main([*home, "plan", "approve", res["plan"], "--items", "i1", "--as-of", AS_OF]) == 0
    assert cli.main([*home, "apply", res["plan"], "--as-of", AS_OF]) == 0
    (sent,) = fake.calls("/canvases.create")
    assert "channel_id" not in sent.json and sent.json["title"]


def _chat_plan(example_home, tmp_path, items):
    path = tmp_path / "items.json"
    path.write_text(json.dumps(items))
    home = ["--home", str(example_home)]
    assert cli.main([*home, "plan", "create", "--skill", "radar", "--items", str(path), "--json", "--as-of", AS_OF]) == 0
    return home


def _fake_chat(example_home, monkeypatch, fake):
    from em_harness import config
    cfg = config.load(homemod.resolve(str(example_home)).config)
    monkeypatch.setattr(plans_cmd, "make_chat_writer", lambda args, cfg_, dry_run=False: pub.ChatWriter(
        HttpClient("https://slack.com/api", transport=fake, sleep=lambda s: None), cfg=cfg, dry_run=dry_run))
    monkeypatch.setattr(plans_cmd, "make_writer", lambda *a, **k: pytest.fail("no tracker writer needed"))


def test_chat_message_posts_only_after_approval_and_once(example_home, tmp_path, monkeypatch, capsys):
    home = _chat_plan(example_home, tmp_path, [{"action": "chat_message", "target": "team",
                                                "params": {"text": "Hi *all*: please tidy your items."}}])
    plan_id = json.loads(capsys.readouterr().out)["id"]
    fake = FakeTransport()
    fake.add("POST", "/chat.postMessage", {"ok": True, "ts": "1700000000.000100"})
    _fake_chat(example_home, monkeypatch, fake)

    assert cli.main([*home, "apply", plan_id, "--as-of", AS_OF]) == 0
    assert fake.calls("/chat.postMessage") == []                 # unapproved: nothing sent
    assert cli.main([*home, "apply", plan_id, "--dry-run", "--as-of", AS_OF]) == 0
    assert cli.main([*home, "plan", "approve", plan_id, "--as-of", AS_OF]) == 0   # blanket: untrusted by default
    assert cli.main([*home, "apply", plan_id, "--as-of", AS_OF]) == 0
    assert fake.calls("/chat.postMessage") == []
    assert cli.main([*home, "plan", "approve", plan_id, "--items", "i1", "--as-of", AS_OF]) == 0
    assert cli.main([*home, "apply", plan_id, "--dry-run", "--as-of", AS_OF]) == 0
    assert fake.calls("/chat.postMessage") == []                 # dry run: nothing sent
    assert cli.main([*home, "apply", plan_id, "--as-of", AS_OF]) == 0
    (sent,) = fake.calls("/chat.postMessage")
    assert sent.json["channel"] == "CEXAMPLE001" and sent.json["text"].startswith("Hi *all*")
    assert sent.json["unfurl_links"] is False and "thread_ts" not in sent.json
    assert cli.main([*home, "apply", plan_id, "--as-of", AS_OF]) == 0
    assert len(fake.calls("/chat.postMessage")) == 1             # never sent twice


def test_chat_message_replies_in_a_thread(example_home, tmp_path, monkeypatch, capsys):
    home = _chat_plan(example_home, tmp_path, [{"action": "chat_message", "target": "team",
                                                "params": {"text": "Follow-up", "thread_ts": "1700000000.000100"}}])
    plan_id = json.loads(capsys.readouterr().out)["id"]
    fake = FakeTransport()
    fake.add("POST", "/chat.postMessage", {"ok": True, "ts": "1700000001.000200"})
    _fake_chat(example_home, monkeypatch, fake)
    assert cli.main([*home, "plan", "approve", plan_id, "--items", "i1", "--as-of", AS_OF]) == 0
    assert cli.main([*home, "apply", plan_id, "--as-of", AS_OF]) == 0
    (sent,) = fake.calls("/chat.postMessage")
    assert sent.json["thread_ts"] == "1700000000.000100"


def test_chat_message_reports_a_slack_error(example_home, tmp_path, monkeypatch, capsys):
    home = _chat_plan(example_home, tmp_path, [{"action": "chat_message", "target": "team", "params": {"text": "Hi"}}])
    plan_id = json.loads(capsys.readouterr().out)["id"]
    fake = FakeTransport()
    fake.add("POST", "/chat.postMessage", {"ok": False, "error": "not_in_channel"})
    _fake_chat(example_home, monkeypatch, fake)
    assert cli.main([*home, "plan", "approve", plan_id, "--items", "i1", "--as-of", AS_OF]) == 0
    capsys.readouterr()
    cli.main([*home, "apply", plan_id, "--as-of", AS_OF])
    out = capsys.readouterr().out
    assert "error" in out and "not_in_channel" in out


def test_chat_message_requires_text_and_refuses_forbidden_scope(example_home, example_raw, tmp_path, monkeypatch, capsys):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps([{"action": "chat_message", "target": "team", "params": {}}]))
    assert cli.main(["--home", str(example_home), "plan", "create", "--skill", "radar", "--items", str(path)]) != 0
    assert "text" in capsys.readouterr().err

    from conftest import write_harness
    example_raw["sources"]["chat"]["channels"][0]["scope"] = "stealth"
    write_harness(example_home, example_raw)
    home = _chat_plan(example_home, tmp_path, [{"action": "chat_message", "target": "team", "params": {"text": "Hi"}}])
    plan_id = json.loads(capsys.readouterr().out)["id"]
    fake = FakeTransport()
    _fake_chat(example_home, monkeypatch, fake)
    assert cli.main([*home, "plan", "approve", plan_id, "--items", "i1", "--as-of", AS_OF]) == 0
    cli.main([*home, "apply", plan_id, "--as-of", AS_OF])
    assert fake.calls("/chat.postMessage") == []
    assert "never_publish_scopes" in capsys.readouterr().out
