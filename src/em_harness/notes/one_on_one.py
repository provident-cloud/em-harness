"""Private 1:1 notes, kept out of every shared table.

Layout, under the instance home's private directory (mode 0700, files 0600):

    private/one-on-one/<member>/<YYYY-MM-DD>.md          verbatim transcript or notes
    private/one-on-one/<member>/<YYYY-MM-DD>.json        structured summary, if one was given
    private/one-on-one/<member>/<YYYY-MM-DD>-2.md        a second session the same day

Nothing here is loaded into the store, indexed or consumed by another skill. The
only read path for other code is `latest()`, which returns the structured
summary's open action items and themes, never the transcript, concerns, growth
notes or quotes.
"""
from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path
from typing import Any

from ..home import Home

SUMMARY_LISTS = ("themes", "concerns", "wins", "quotes")
EXPOSED = ("open_action_items", "themes")
_NAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:-(\d+))?\.md$")


class OneOnOneError(ValueError):
    pass


def member_dir(home: Home, member: str) -> Path:
    return home.private / "one-on-one" / member


def _private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    for p in (path, path.parent):
        p.chmod(0o700)


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    path.chmod(0o600)


def validate_summary(raw: Any) -> dict[str, Any]:
    """Normalize a structured summary. Accepted keys: action_items
    [{owner, text, done}], themes, concerns, wins, quotes (lists of strings),
    growth {strengths, development}."""
    if not isinstance(raw, dict):
        raise OneOnOneError("summary must be a JSON object")
    unknown = set(raw) - {"action_items", "growth", *SUMMARY_LISTS}
    if unknown:
        raise OneOnOneError(f"summary has unknown key(s): {', '.join(sorted(unknown))}")
    out: dict[str, Any] = {"action_items": []}
    for i, item in enumerate(raw.get("action_items") or []):
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict) or not str(item.get("text") or "").strip():
            raise OneOnOneError(f"action_items[{i}] needs text")
        out["action_items"].append({"owner": item.get("owner"), "text": str(item["text"]).strip(),
                                    "done": bool(item.get("done", False))})
    for key in SUMMARY_LISTS:
        values = raw.get(key) or []
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise OneOnOneError(f"{key} must be a list of strings")
        out[key] = [v.strip() for v in values if v.strip()]
    growth = raw.get("growth") or {}
    if not isinstance(growth, dict):
        raise OneOnOneError("growth must be an object with strengths and development")
    out["growth"] = {k: [str(v) for v in growth.get(k) or []] for k in ("strengths", "development")}
    return out


def add(home: Home, member: str, text: str, *, on: date, summary: dict[str, Any] | None = None,
        source: str = "stdin") -> Path:
    """Store a session. Never overwrites: a second session the same day gets a suffix."""
    if not text.strip():
        raise OneOnOneError("nothing to store: the transcript is empty")
    clean = validate_summary(summary) if summary is not None else None
    d = member_dir(home, member)
    _private_dir(d)
    n = 1
    while True:
        stem = on.isoformat() + ("" if n == 1 else f"-{n}")
        md = d / f"{stem}.md"
        if not md.exists():
            break
        n += 1
    header = f"<!-- member: {member} | date: {on.isoformat()} | source: {source} -->\n\n"
    _write_private(md, header + text if text.endswith("\n") else header + text + "\n")
    if clean is not None:
        _write_private(d / f"{stem}.json", json.dumps(clean, indent=2, ensure_ascii=False) + "\n")
    return md


def _sessions(home: Home, member: str) -> list[tuple[date, int, Path]]:
    d = member_dir(home, member)
    if not d.exists():
        return []
    out = []
    for p in d.iterdir():
        m = _NAME_RE.match(p.name)
        if m:
            out.append((date.fromisoformat(m.group(1)), int(m.group(2) or 1), p))
    return sorted(out)


def list_(home: Home, member: str) -> list[dict[str, Any]]:
    """Sessions oldest first: date, file and counts only, never content."""
    out = []
    for on, n, md in _sessions(home, member):
        js = md.with_suffix(".json")
        counts = None
        if js.exists():
            s = json.loads(js.read_text(encoding="utf-8"))
            counts = {"action_items": len(s["action_items"]),
                      "open_action_items": sum(not a["done"] for a in s["action_items"]),
                      "themes": len(s["themes"])}
        out.append({"date": on.isoformat(), "session": n, "file": str(md), "has_summary": js.exists(),
                    "counts": counts})
    return out


def latest(home: Home, member: str, *, today: date) -> dict[str, Any] | None:
    """The newest session that has a summary: its open action items and themes.
    None when there is no summarized session (a brief then omits the section)."""
    for on, n, md in reversed(_sessions(home, member)):
        js = md.with_suffix(".json")
        if not js.exists():
            continue
        s = json.loads(js.read_text(encoding="utf-8"))
        return {
            "member": member, "date": on.isoformat(), "session": n, "days_ago": (today - on).days,
            "open_action_items": [{"owner": a["owner"], "text": a["text"]} for a in s["action_items"] if not a["done"]],
            "themes": s["themes"],
        }
    return None
