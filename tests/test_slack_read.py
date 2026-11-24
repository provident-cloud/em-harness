"""`emh slack read`: link parsing, thread and channel reads, with a fake transport."""
import json

import pytest

from em_harness import cli, secrets
from em_harness.collectors.http import HttpClient
from em_harness.commands import slack as slack_cmd
from em_harness.slackread import SlackReadError, Target, parse_url

from http_fake import FakeTransport

USERS = {"U1": {"name": "alice", "profile": {"display_name": "alice", "real_name": "Alice Anders"}},
         "U2": {"name": "stranger", "profile": {"display_name": "Sam Stranger"}},
         "UB": {"name": "deploybot", "is_bot": True, "profile": {}}}


def test_parse_url_forms():
    assert parse_url("https://example.slack.com/archives/CEXAMPLE001/p1700000000000100") == \
        Target("CEXAMPLE001", "1700000000.000100")
    reply = "https://example.slack.com/archives/CEXAMPLE001/p1700000099000200?thread_ts=1700000000.000100&cid=CEXAMPLE001"
    assert parse_url(reply) == Target("CEXAMPLE001", "1700000000.000100")
    assert parse_url("https://example.slack.com/archives/CEXAMPLE001") == Target("CEXAMPLE001", None)
    with pytest.raises(SlackReadError):
        parse_url("https://example.com/not-a-chat-link")


@pytest.fixture
def fake(example_home, monkeypatch):
    t = FakeTransport()
    t.add("GET", "/users.info", lambda seen: {"ok": True, "user": USERS.get(seen.q("user"), {})}
          if seen.q("user") in USERS else {"ok": False, "error": "user_not_found"})
    monkeypatch.setattr(secrets, "resolve", lambda ref, label=None: "xoxb-test")
    monkeypatch.setattr(slack_cmd, "make_client",
                        lambda token: HttpClient("https://slack.com/api", transport=t, sleep=lambda s: None,
                                                 headers={"Authorization": f"Bearer {token}"}))
    return t


def test_thread_read_renders_roster_ids_and_mentions(example_home, fake, capsys):
    fake.add("GET", "/conversations.replies", {"ok": True, "messages": [
        {"ts": "1700000000.000100", "user": "U1", "text": "rollout plan for ENG-123?", "reply_count": 2},
        {"ts": "1700000050.000100", "user": "U2", "text": "<@U1> looks good", "thread_ts": "1700000000.000100"},
        {"ts": "1700000060.000100", "bot_id": "B1", "username": "deploybot", "text": "deployed",
         "thread_ts": "1700000000.000100"},
    ]})
    url = "https://example.slack.com/archives/CEXAMPLE001/p1700000000000100"
    assert cli.main(["--home", str(example_home), "slack", "read", url]) == 0
    out = capsys.readouterr().out
    assert "Thread 1700000000.000100 in CEXAMPLE001 (3 messages" in out
    assert "alice" in out and "Sam Stranger" in out and "@alice looks good" in out
    assert "deploybot [bot]" in out
    call = fake.calls("/conversations.replies")[0]
    assert call.q("channel") == "CEXAMPLE001" and call.q("ts") == "1700000000.000100"
    assert call.headers["Authorization"] == "Bearer xoxb-test"


def test_channel_read_json_oldest_first(example_home, fake, capsys):
    fake.add("GET", "/conversations.history", {"ok": True, "messages": [
        {"ts": "1700000200.000000", "user": "U2", "text": "second"},
        {"ts": "1700000100.000000", "user": "U1", "text": "first", "reply_count": 4},
    ]})
    assert cli.main(["--home", str(example_home), "slack", "read", "--channel", "CEXAMPLE001",
                     "--limit", "10", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["kind"] == "channel"
    assert [m["text"] for m in doc["messages"]] == ["first", "second"]
    assert doc["messages"][0]["member"] == "alice" and doc["messages"][1]["member"] is None
    assert fake.calls("/conversations.history")[0].q("limit") == "10"


def test_api_error_is_reported(example_home, fake, capsys):
    fake.add("GET", "/conversations.history", {"ok": False, "error": "not_in_channel"})
    assert cli.main(["--home", str(example_home), "slack", "read", "--channel", "CEXAMPLE001"]) == 1
    assert "not_in_channel" in capsys.readouterr().err


def test_argument_rules(example_home, fake, capsys):
    assert cli.main(["--home", str(example_home), "slack", "read"]) == 1
    assert cli.main(["--home", str(example_home), "slack", "read", "https://example.slack.com/archives/C1",
                     "--channel", "C1"]) == 1
