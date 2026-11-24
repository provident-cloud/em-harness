"""`emh delegate add|list|close|due|stats`."""
from __future__ import annotations

import argparse
from datetime import timedelta

from .. import dates
from ..cliutil import emit, err, load_config, open_store, parse_as_of, table
from ..identity import Identity
from ..notes import delegations as dl


def _ctx(args):
    cfg = load_config(args)
    if cfg is None:
        raise SystemExit(1)
    return cfg, Identity(cfg.harness), parse_as_of(args.as_of)


def _member(identity: Identity, raw: str | None) -> str | None:
    if raw is None:
        return None
    member = identity.lookup(raw)
    if member is None:
        err(f"{raw!r} is not on the roster")
        raise SystemExit(1)
    return member


def cmd_add(args: argparse.Namespace) -> int:
    cfg, identity, now = _ctx(args)
    try:
        with open_store(args) as conn:
            d = dl.add(conn, assignee=args.person, action=" ".join(args.action), now=now,
                       tz=cfg.harness.cadence.timezone, resolve=identity.lookup, due=args.due,
                       default_business_days=cfg.harness.delegations.default_due_business_days,
                       issue=args.issue, priority=args.priority, source=args.source)
    except (dl.DelegationError, ValueError) as e:
        err(str(e))
        return 1
    if args.json:
        emit(d, True)
    else:
        print(f"delegated {d['id']} to {d['assignee_id']}: {d['action']} (due {d['due_date']:%a %b %d})")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    cfg, identity, _ = _ctx(args)
    with open_store(args) as conn:
        rows = dl.list_(conn, status=None if args.status == "all" else args.status,
                        assignee=_member(identity, args.person))
    if args.json:
        emit(rows, True)
        return 0
    if not rows:
        print("no delegations")
        return 0
    out = [("id", "who", "due", "status", "outcome", "action")]
    for r in rows:
        out.append((r["id"], r["assignee_id"], r["due_date"], r["status"], r["outcome"] or "", r["action"][:60]))
    table(out)
    return 0


def cmd_close(args: argparse.Namespace) -> int:
    cfg, _, now = _ctx(args)
    try:
        with open_store(args) as conn:
            d = dl.close(conn, args.id, now=now, tz=cfg.harness.cadence.timezone, outcome=args.outcome,
                         note=args.note, closed_by="auto" if args.auto else "manual")
    except dl.DelegationError as e:
        err(str(e))
        return 1
    line = f"closed {d['id']} ({d['outcome']})"
    if d["response_hours"] is not None:
        line += f": {d['response_hours'] / 24:.1f} days" + ("" if d["on_time"] else f", {d['days_late']:.1f} days late")
    print(line)
    return 0


def cmd_due(args: argparse.Namespace) -> int:
    cfg, identity, now = _ctx(args)
    today = dates.local_date(now, cfg.harness.cadence.timezone)
    with open_store(args) as conn:
        rows = dl.due(conn, today=today, due_soon_days=cfg.harness.delegations.due_soon_days,
                      assignee=_member(identity, args.person))
    if args.overdue:
        rows = [r for r in rows if r["follow_up"] == "overdue"]
    if args.json:
        emit(rows, True)
        return 0
    counts = {k: sum(r["follow_up"] == k for r in rows) for k in dl.STATUS_ORDER}
    print(f"{len(rows)} open | {counts['overdue']} overdue | {counts['due_soon']} due soon | {counts['open']} later")
    if rows:
        out = [("id", "who", "status", "due", "activity", "action")]
        for r in rows:
            out.append((r["id"], r["assignee_id"], r["follow_up"], f"{r['due_date']} ({r['days_left']:+d}d)",
                        r["activity"]["level"], r["action"][:50]))
        table(out)
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    cfg, _, now = _ctx(args)
    c = cfg.harness.delegations
    with open_store(args) as conn:
        stats = dl.responsiveness(conn, since=now - timedelta(days=args.days), exclude={cfg.harness.manager.id},
                                  on_time_floor=c.flag_on_time_below, hours_ceiling=c.flag_response_hours_above)
    if args.json:
        emit(stats, True)
        return 0
    if not stats:
        print("no closed delegations in the window")
        return 0
    out = [("who", "closed", "delivered", "on time", "avg hours", "flags")]
    for who, s in stats.items():
        out.append((who, s["total"], s["delivered_count"], f"{s['on_time_pct']:.0%}",
                    "-" if s["avg_response_hours"] is None else s["avg_response_hours"], "; ".join(s["flags"])))
    table(out)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("delegate", help="track actions handed to team members")
    dsub = p.add_subparsers(dest="delegate_cmd", required=True)

    add = dsub.add_parser("add", help="hand an action to someone")
    add.add_argument("person", help="roster id or handle")
    add.add_argument("action", nargs="+")
    add.add_argument("--due", help="2026-03-20, friday, next monday, tomorrow, eod, 3d, 2bd "
                                   "(default: delegations.default_due_business_days)")
    add.add_argument("--issue", help="linked work item key; its progress counts as activity")
    add.add_argument("--priority", choices=dl.PRIORITIES, default="normal")
    add.add_argument("--source", default="manual")
    add.add_argument("--as-of", help=argparse.SUPPRESS)
    add.add_argument("--json", action="store_true")
    add.set_defaults(fn=cmd_add)

    ls = dsub.add_parser("list", help="delegations (default: open)")
    ls.add_argument("--person")
    ls.add_argument("--status", choices=["open", "closed", "all"], default="open")
    ls.add_argument("--as-of", help=argparse.SUPPRESS)
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(fn=cmd_list)

    cl = dsub.add_parser("close", help="close a delegation with an outcome")
    cl.add_argument("id")
    cl.add_argument("--outcome", choices=dl.OUTCOMES, default="delivered")
    cl.add_argument("--note")
    cl.add_argument("--auto", action="store_true", help="closed because the linked item reached review or done")
    cl.add_argument("--as-of", help=argparse.SUPPRESS)
    cl.set_defaults(fn=cmd_close)

    du = dsub.add_parser("due", help="open delegations by follow-up status, with detected activity")
    du.add_argument("--person")
    du.add_argument("--overdue", action="store_true")
    du.add_argument("--as-of", help=argparse.SUPPRESS)
    du.add_argument("--json", action="store_true")
    du.set_defaults(fn=cmd_due)

    st = dsub.add_parser("stats", help="responsiveness per person over closed delegations")
    st.add_argument("--days", type=int, default=30)
    st.add_argument("--as-of", help=argparse.SUPPRESS)
    st.add_argument("--json", action="store_true")
    st.set_defaults(fn=cmd_stats)
