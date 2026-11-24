"""`emh 1on1 note add|list|latest`: private 1:1 notes."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from .. import dates
from .. import home as homemod
from ..cliutil import emit, err, load_config, parse_as_of, table
from ..identity import Identity
from ..notes import one_on_one as ooo


def _member(args) -> tuple[str, object] | None:
    cfg = load_config(args)
    if cfg is None:
        return None
    member = Identity(cfg.harness).lookup(args.member)
    if member is None or member == cfg.harness.manager.id:
        err(f"{args.member!r} is not a team member")
        return None
    return member, cfg


def cmd_add(args: argparse.Namespace) -> int:
    found = _member(args)
    if found is None:
        return 1
    member, cfg = found
    if args.file:
        text, source = Path(args.file).read_text(encoding="utf-8"), "file"
    else:
        text, source = sys.stdin.read(), "stdin"
    try:
        summary = json.loads(Path(args.summary).read_text(encoding="utf-8")) if args.summary else None
        on = date.fromisoformat(args.date) if args.date else dates.local_date(parse_as_of(args.as_of),
                                                                              cfg.harness.cadence.timezone)
        path = ooo.add(homemod.resolve(args.home), member, text, on=on, summary=summary, source=source)
    except (ooo.OneOnOneError, json.JSONDecodeError, ValueError) as e:
        err(str(e))
        return 1
    # Counts only: the content stays in the private file.
    msg = f"saved {path}"
    if summary is not None:
        s = ooo.validate_summary(summary)
        msg += f" ({len(s['action_items'])} action items, {len(s['themes'])} themes)"
    print(msg)
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    found = _member(args)
    if found is None:
        return 1
    rows = ooo.list_(homemod.resolve(args.home), found[0])
    if args.json:
        emit(rows, True)
        return 0
    if not rows:
        print("no 1:1 notes")
        return 0
    out = [("date", "session", "summary", "open items", "file")]
    for r in rows:
        c = r["counts"] or {}
        out.append((r["date"], r["session"], "yes" if r["has_summary"] else "no", c.get("open_action_items", ""),
                    r["file"]))
    table(out)
    return 0


def cmd_latest(args: argparse.Namespace) -> int:
    found = _member(args)
    if found is None:
        return 1
    member, cfg = found
    today = dates.local_date(parse_as_of(args.as_of), cfg.harness.cadence.timezone)
    out = ooo.latest(homemod.resolve(args.home), member, today=today)
    if args.json:
        emit(out, True)
        return 0
    if out is None:
        print("no summarized 1:1 notes")
        return 0
    print(f"{out['date']} ({out['days_ago']} days ago)")
    for a in out["open_action_items"]:
        print(f"  [ ] {('(' + a['owner'] + ') ') if a['owner'] else ''}{a['text']}")
    for t in out["themes"]:
        print(f"  - {t}")
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("1on1", help="private 1:1 notes (never loaded into shared tables)")
    osub = p.add_subparsers(dest="oneonone_cmd", required=True)
    note = osub.add_parser("note", help="store or read 1:1 notes")
    nsub = note.add_subparsers(dest="oneonone_note_cmd", required=True)

    add = nsub.add_parser("add", help="store a transcript or notes for a member")
    add.add_argument("member", help="roster id or handle")
    src = add.add_mutually_exclusive_group(required=True)
    src.add_argument("--file")
    src.add_argument("--stdin", action="store_true")
    add.add_argument("--summary", help="JSON file: action_items, themes, growth, concerns, wins, quotes")
    add.add_argument("--date", help="session date (default today)")
    add.add_argument("--as-of", help=argparse.SUPPRESS)
    add.set_defaults(fn=cmd_add)

    ls = nsub.add_parser("list", help="sessions for a member: dates and counts, no content")
    ls.add_argument("member")
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(fn=cmd_list)

    la = nsub.add_parser("latest", help="open action items and themes from the newest summarized session")
    la.add_argument("member")
    la.add_argument("--as-of", help=argparse.SUPPRESS)
    la.add_argument("--json", action="store_true")
    la.set_defaults(fn=cmd_latest)
