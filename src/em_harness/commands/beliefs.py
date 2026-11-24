"""`emh belief add|list|resolve|expire|calibration`."""
from __future__ import annotations

import argparse

from .. import beliefs
from ..cliutil import emit, err, load_config, open_store, parse_as_of, parse_until, table
from ..identity import Identity


def _member_resolver(args: argparse.Namespace):
    cfg = load_config(args)
    if cfg is None:
        raise SystemExit(1)
    return Identity(cfg.harness).lookup


def cmd_add(args: argparse.Namespace) -> int:
    t = beliefs.TYPES[args.belief_type]
    values = {f.name: getattr(args, f.name) for f in t.fields}
    now = parse_as_of(args.as_of)
    try:
        expires = parse_until(args.expires, now) if args.expires else None
        resolver = _member_resolver(args) if any(f.kind == "member" and values.get(f.name) for f in t.fields) else None
        with open_store(args) as conn:
            row = beliefs.add(conn, t.name, values, source=args.source, now=now, review_by=args.review_by,
                              expires_at=expires, resolve_member=resolver)
    except (beliefs.BeliefError, ValueError) as e:
        err(str(e))
        return 1
    if args.json:
        emit(row, True)
    else:
        print(f"added {row['id']}")
    return 0


def _summary(row: dict) -> str:
    t = beliefs.TYPES[row["type"]]
    text = str(row.get(t.summary_field) or "")
    if row["type"] == "prediction":
        text = f"{row['probability']:.0%} {text}"
    if row["type"] == "team_state":
        text = f"{row.get('member_id') or 'team'} {row['aspect']}: {text}"
    return text[:80]


def cmd_list(args: argparse.Namespace) -> int:
    with open_store(args) as conn:
        rows = beliefs.list_(conn, args.belief_type, as_of=parse_as_of(args.as_of), status=args.status,
                             include_expired=args.all)
    if args.json:
        emit(rows, True)
        return 0
    if not rows:
        print("no beliefs")
        return 0
    out = [("id", "status", "flags", "summary")]
    for r in rows:
        flags = ",".join(f for f in ("needs_review", "overdue") if r[f]) or ("" if r["live"] else "not live")
        out.append((r["id"], r["status"], flags, _summary(r)))
    table(out)
    return 0


def cmd_resolve(args: argparse.Namespace) -> int:
    outcome = None if args.outcome is None else args.outcome == "true"
    try:
        with open_store(args) as conn:
            row = beliefs.resolve(conn, args.id, args.status, resolution=args.note, outcome=outcome,
                                  now=parse_as_of(args.as_of))
    except beliefs.BeliefError as e:
        err(str(e))
        return 1
    print(f"{row['id']} {row['status']}")
    return 0


def cmd_expire(args: argparse.Namespace) -> int:
    try:
        with open_store(args) as conn:
            changed = beliefs.expire(conn, args.ids or None, as_of=parse_as_of(args.as_of))
    except beliefs.BeliefError as e:
        err(str(e))
        return 1
    print(f"expired {len(changed)}" + (f": {', '.join(changed)}" if changed else ""))
    return 0


def cmd_calibration(args: argparse.Namespace) -> int:
    with open_store(args) as conn:
        rows = beliefs.list_(conn, "prediction", status="resolved")
    summary = beliefs.calibration(rows)
    if args.json:
        emit(summary, True)
        return 0
    if not summary["resolved"]:
        print("no resolved predictions yet")
        return 0
    print(f"resolved {summary['resolved']}  brier {summary['brier']}  hit rate {summary['hit_rate']:.0%}  "
          f"mean stated {summary['mean_probability']:.0%}  overconfidence {summary['overconfidence']:+.2f}")
    rows_ = [("bin", "n", "stated", "observed")]
    for b in summary["bins"]:
        rows_.append((f"{b['range'][0]:.0%}-{b['range'][1]:.0%}", b["n"],
                      f"{b['mean_probability']:.0%}", f"{b['observed_rate']:.0%}"))
    table(rows_)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("belief", help="typed beliefs: risks, commitments, predictions, baselines, team state")
    bsub = p.add_subparsers(dest="belief_cmd", required=True)

    add = bsub.add_parser("add", help="record a belief")
    types = add.add_subparsers(dest="belief_type", required=True)
    for t in beliefs.TYPES.values():
        tp = types.add_parser(t.name, help=f"add a {t.name.replace('_', ' ')}")
        for f in t.fields:
            flag = "--" + f.name.replace("_id", "").replace("_", "-")
            kw: dict = {"dest": f.name, "help": f.help or None}
            if f.choices:
                kw["choices"] = f.choices
            tp.add_argument(flag, required=f.required, **kw)
        tp.add_argument("--source", default="manual", help="where this came from (default manual)")
        tp.add_argument("--review-by", help="date to look at it again (YYYY-MM-DD)")
        tp.add_argument("--expires", help="when it stops holding: ISO date/time or 30d from now")
        tp.add_argument("--as-of", help=argparse.SUPPRESS)
        tp.add_argument("--json", action="store_true")
        tp.set_defaults(fn=cmd_add)

    ls = bsub.add_parser("list", help="live beliefs (open, not expired) unless widened")
    ls.add_argument("belief_type", nargs="?", choices=list(beliefs.TYPES))
    ls.add_argument("--status", help="only this status (includes closed rows)")
    ls.add_argument("--all", action="store_true", help="include expired and closed rows")
    ls.add_argument("--as-of", help=argparse.SUPPRESS)
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(fn=cmd_list)

    rs = bsub.add_parser("resolve", help="close a belief: risk mitigated|accepted|closed, commitment "
                                         "kept|missed|dropped, prediction resolved (with --outcome), ...")
    rs.add_argument("id")
    rs.add_argument("status")
    rs.add_argument("--outcome", choices=["true", "false"], help="predictions: did it come true")
    rs.add_argument("--note", help="how it ended")
    rs.add_argument("--as-of", help=argparse.SUPPRESS)
    rs.set_defaults(fn=cmd_resolve)

    ex = bsub.add_parser("expire", help="expire the given ids, or sweep every belief whose expiry has passed")
    ex.add_argument("ids", nargs="*")
    ex.add_argument("--as-of", help=argparse.SUPPRESS)
    ex.set_defaults(fn=cmd_expire)

    cal = bsub.add_parser("calibration", help="how stated probabilities matched outcomes")
    cal.add_argument("--json", action="store_true")
    cal.set_defaults(fn=cmd_calibration)
