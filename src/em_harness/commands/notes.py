"""`emh note add|list|consume|delete`: the captured-notes log."""
from __future__ import annotations

import argparse
import sys

from .. import dates
from .. import home as homemod
from ..cliutil import emit, err, load_config, open_store, parse_as_of, parse_since, table
from ..identity import Identity
from ..notes import intake


def _known_customers(cfg) -> set[str]:
    return {m.casefold() for t in cfg.harness.stakeholders.tiers for m in t.members}


def cmd_add(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    h = homemod.resolve(args.home)
    now = parse_as_of(args.as_of)
    tz = cfg.harness.cadence.timezone
    identity = Identity(cfg.harness)
    try:
        cost = None
        if args.flag == "cost" or any(v is not None for v in (args.cost_metric, args.cost_value, args.cost_source)):
            cost = intake.build_cost(metric=args.cost_metric, value=args.cost_value, source=args.cost_source,
                                     baseline_date=args.cost_baseline_date, customer=args.cost_customer,
                                     today=dates.local_date(now, tz))
        unknown = [p for p in args.person if identity.lookup(p) is None]
        record = intake.add(h, flag=args.flag, text=" ".join(args.text), now=now, tz=tz, issues=args.issue,
                            people=args.person, resolve_person=identity.lookup, source=args.source,
                            confidence=args.confidence, tags=args.tag, cost=cost)
    except (intake.NoteError, ValueError) as e:
        err(str(e))
        return 1
    for p in unknown:
        print(f"warning: {p!r} is not on the roster; kept as typed", file=sys.stderr)
    if cost and cost.customer and cost.customer.casefold() not in _known_customers(cfg):
        print(f"warning: customer {cost.customer!r} is not in any stakeholders tier", file=sys.stderr)
    if args.flag == "kudos" and not args.person:
        print("warning: kudos without --person credits nobody", file=sys.stderr)
    with open_store(args) as conn:
        intake.sync(conn, h, tz)
    if args.json:
        emit(record, True)
        return 0
    line = f"logged [{record['flag']}] {record['id']}: {record['text'][:60]}"
    if record["issues"]:
        line += f"  (linked {', '.join(record['issues'])})"
    if record["person_ids"]:
        line += f"  (tagged {', '.join(record['person_ids'])})"
    print(line)
    return 0


def _sync(args: argparse.Namespace, conn, cfg) -> intake.LoadReport:
    report = intake.sync(conn, homemod.resolve(args.home), cfg.harness.cadence.timezone)
    for b in report.bad_lines:
        print(f"warning: skipped {b}", file=sys.stderr)
    return report


def cmd_list(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    as_of = parse_as_of(args.as_of)
    try:
        since = parse_since(args.since, as_of) if args.since else None
    except ValueError:
        err(f"--since expects 7d, 12h or an ISO date, got {args.since!r}")
        return 1
    with open_store(args) as conn:
        _sync(args, conn, cfg)
        rows = intake.query(conn, since=since, flags=args.flag, unconsumed_by=args.unconsumed_by,
                            period=args.period, issue=args.issue, person=args.person, as_of=as_of,
                            max_age_days=None if args.all else cfg.harness.notes.max_age_days)
    if args.json:
        emit([intake.compact(r) for r in rows], True)
        return 0
    if not rows:
        print("no notes")
        return 0
    out = [("id", "when", "flag", "issues", "people", "text")]
    for r in rows:
        out.append((r["id"], r["ts"].strftime("%Y-%m-%d %H:%M"), r["flag"], ",".join(r["issues"]),
                    ",".join(r["person_ids"] or r["people_raw"]), r["text"][:70]))
    table(out)
    return 0


def cmd_consume(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    h = homemod.resolve(args.home)
    now = parse_as_of(args.as_of)
    period = args.period or dates.local_date(now, cfg.harness.cadence.timezone).isoformat()
    with open_store(args) as conn:
        _sync(args, conn, cfg)
        known = {r[0] for r in conn.execute("SELECT id FROM notes").fetchall()}
        try:
            done = intake.consume(h, args.ids, by=args.by, period=period, now=now, known=known)
        except intake.NoteError as e:
            err(str(e))
            return 1
        intake.sync(conn, h, cfg.harness.cadence.timezone)
    print(f"consumed {len(done)} by {args.by} for {period}" + (f" ({len(args.ids) - len(done)} already)"
                                                              if len(done) < len(args.ids) else ""))
    return 0


def cmd_delete(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    h = homemod.resolve(args.home)
    try:
        removed = intake.delete(h, args.ids)
    except intake.NoteError as e:
        err(str(e))
        return 1
    with open_store(args) as conn:
        _sync(args, conn, cfg)
    if args.json:
        emit(removed, True)
        return 0
    for r in removed:
        print(f"deleted [{r.get('flag')}] {r['id']}: {str(r.get('text', ''))[:60]}")
    print("run `emh search index` to drop them from the search index, if you use it")
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("note", help="captured notes: decisions, signals, kudos, risks, costs, context")
    nsub = p.add_subparsers(dest="note_cmd", required=True)

    add = nsub.add_parser("add", help="append a note to today's log")
    add.add_argument("text", nargs="+")
    add.add_argument("--flag", choices=intake.FLAGS, default="context")
    add.add_argument("--issue", action="append", default=[], help="work item key (repeatable)")
    add.add_argument("--person", action="append", default=[], help="roster id or handle (repeatable)")
    add.add_argument("--source", help="who reported it, when it is not your own observation")
    add.add_argument("--confidence", choices=intake.CONFIDENCE,
                     help="self-reported: a first-person account by --person (needs --source)")
    add.add_argument("--tag", action="append", default=[])
    add.add_argument("--cost-metric", choices=list(intake.COST_METRICS))
    add.add_argument("--cost-value", help="a bare number in the metric's unit")
    add.add_argument("--cost-source", help="where the number was measured or who stated it")
    add.add_argument("--cost-baseline-date", help="when the number held (default today)")
    add.add_argument("--cost-customer", help="the affected customer, if any")
    add.add_argument("--as-of", help=argparse.SUPPRESS)
    add.add_argument("--json", action="store_true")
    add.set_defaults(fn=cmd_add)

    ls = nsub.add_parser("list", help="notes, oldest first (default: the last notes.max_age_days days)")
    ls.add_argument("--since", help="7d, 12h or an ISO date")
    ls.add_argument("--flag", action="append", default=[], choices=intake.FLAGS)
    ls.add_argument("--unconsumed-by", metavar="CONSUMER", help="only notes this consumer has not used")
    ls.add_argument("--period", help="with --unconsumed-by: only count uses for this period")
    ls.add_argument("--issue")
    ls.add_argument("--person", help="roster id")
    ls.add_argument("--all", action="store_true", help="ignore notes.max_age_days")
    ls.add_argument("--as-of", help=argparse.SUPPRESS)
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(fn=cmd_list)

    co = nsub.add_parser("consume", help="record that a consumer used these notes")
    co.add_argument("ids", nargs="+")
    co.add_argument("--by", required=True, metavar="CONSUMER")
    co.add_argument("--period", help="what the consumer worked on, e.g. a date or ISO week (default today)")
    co.add_argument("--as-of", help=argparse.SUPPRESS)
    co.set_defaults(fn=cmd_consume)

    de = nsub.add_parser("delete", help="remove notes captured by mistake, with their consumption records")
    de.add_argument("ids", nargs="+")
    de.add_argument("--json", action="store_true")
    de.set_defaults(fn=cmd_delete)
