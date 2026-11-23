"""Chat collector for Slack (Web API).

One unit per configured channel, and every configured channel is read: there is
no way to collect a subset, because a brief built from some channels reads as if
it covered all of them. A channel that fails is recorded as a failed unit, so the
run is partial and consumers know which channel is missing.

Each run replaces a rolling window (`window_days`, or `--since`) per channel:
top-level messages plus every reply in threads started inside the window, since a
thread keeps gaining replies after its first message. Each row carries the
channel's configured `scope`, so publishing rules are a WHERE clause.

People are resolved to roster ids through their configured Slack handle (a user id
or a user name); users.info is asked once per person per run. Message text is
stored as data and never interpreted.

Calls are paced and a `ratelimited` answer is retried after a pause.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .base import Collector, Fetched
from .http import HttpClient, paginate
from .registry import register

API = "https://slack.com/api"
MIN_INTERVAL_S = 1.1
RATELIMIT_RETRIES = 3
RATELIMIT_PAUSE_S = 5.0
SKIP_SUBTYPES = {"channel_join", "channel_leave", "channel_topic", "channel_purpose", "channel_name",
                 "channel_archive", "channel_unarchive"}


class SlackError(RuntimeError):
    pass


def ts_to_datetime(ts: str | None) -> datetime | None:
    return datetime.fromtimestamp(float(ts), timezone.utc) if ts else None


class SlackCollector(Collector):
    name = "slack"
    section = "chat"
    kind = "slack"
    tables = {"chat_messages": "snapshot"}
    unit_column = {"chat_messages": "channel_key"}
    empty_ok = frozenset({"chat_messages"})
    max_age_minutes = 6 * 60

    def units(self) -> list[str]:
        return [c.key for c in self.settings.channels]

    def _client(self) -> HttpClient:
        if not hasattr(self, "_slack"):
            token = self.secret("credential")
            self._slack = self.http(API, headers={"Authorization": f"Bearer {token}"}, min_interval=MIN_INTERVAL_S)
            self._users: dict[str, dict[str, Any]] = {}
        return self._slack

    def _call(self, method: str, **params: Any) -> dict:
        for attempt in range(RATELIMIT_RETRIES + 1):
            body = self._client().get(f"/{method}", params=params) or {}
            if body.get("ok"):
                return body
            if body.get("error") == "ratelimited" and attempt < RATELIMIT_RETRIES:
                self.ctx.sleep(RATELIMIT_PAUSE_S * (attempt + 1))
                continue
            raise SlackError(f"{method}: {body.get('error') or 'unknown error'}")
        raise AssertionError("unreachable")

    def _pages(self, method: str, key: str, what: str, **params: Any) -> list[dict]:
        def page(cursor):
            body = self._call(method, **params, limit=200, cursor=cursor)
            nxt = (body.get("response_metadata") or {}).get("next_cursor") or None
            return body.get(key) or [], nxt
        return paginate(page, what=what)

    def fetch(self, unit, since, cursor) -> Fetched:
        channel = self.settings.channel(unit)
        start = since or self.now() - timedelta(days=self.settings.window_days)
        top = self._pages("conversations.history", "messages", f"history of {unit}",
                          channel=channel.id, oldest=f"{start.timestamp():.6f}")
        messages: dict[str, dict] = {}
        for m in top:
            messages.setdefault(m.get("ts"), m)
        for parent in [m for m in top if (m.get("reply_count") or 0) > 0]:
            replies = self._pages("conversations.replies", "messages", f"thread {parent['ts']} in {unit}",
                                  channel=channel.id, ts=parent["ts"])
            for r in replies:
                if r.get("ts") != parent["ts"]:
                    messages.setdefault(r.get("ts"), r)
        rows = [self._row(channel, m) for m in messages.values() if m.get("subtype") not in SKIP_SUBTYPES]
        return Fetched({"chat_messages": rows})

    def _user(self, uid: str | None) -> dict[str, Any]:
        if not uid:
            return {}
        self._client()
        if uid not in self._users:
            try:
                u = self._call("users.info", user=uid).get("user") or {}
            except SlackError:
                u = {}  # deleted or external users: keep the raw id rather than fail the channel
            prof = u.get("profile") or {}
            self._users[uid] = {
                "names": [prof.get("display_name"), prof.get("real_name"), u.get("name")],
                "label": prof.get("display_name") or prof.get("real_name") or u.get("name") or uid,
                "is_bot": bool(u.get("is_bot")),
            }
        return self._users[uid]

    def _row(self, channel, m: dict) -> dict[str, Any]:
        ts, thread_ts = m.get("ts"), m.get("thread_ts")
        is_reply = bool(thread_ts and thread_ts != ts)
        uid = m.get("user")
        info = self._user(uid)
        bot = bool(m.get("bot_id")) or m.get("subtype") == "bot_message" or info.get("is_bot", False)
        raw = info.get("label") or m.get("username") or (m.get("bot_profile") or {}).get("name") or uid
        host = self.settings.workspace_host
        link = None
        if host and ts:
            link = f"https://{host}/archives/{channel.id}/p{ts.replace('.', '')}"
            if is_reply:
                link += f"?thread_ts={thread_ts}&cid={channel.id}"
        return {
            "channel_id": channel.id,
            "channel_key": channel.key,
            "scope": channel.scope,
            "ts": ts,
            "thread_ts": thread_ts,
            "is_reply": is_reply,
            "user_raw": raw,
            "user_id": None if bot else self.member(uid, *info.get("names", [])),
            "is_bot": bot,
            "text": m.get("text") or "",
            "reply_count": m.get("reply_count") or 0,
            "latest_reply": m.get("latest_reply"),
            "permalink": link,
            "posted_at": ts_to_datetime(ts),
        }


register(SlackCollector)
