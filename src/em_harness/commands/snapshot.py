"""`emh snapshot save|show|compare|set`: weekly metric snapshots."""
from __future__ import annotations

import argparse
import json

from .. import dates, snapshots
from .. import home as homemod
from ..cliutil import emit, err, load_config, open_store, parse_as_of, table
from ..context.base import Ctx
from ..scoring import weekly as wk


def _week(args, cfg, as_of) -> str:
    week = args.week or dates.iso_week(dates.local_date(as_of, cfg.harness.cadence.timezone))
    dates.parse_week(week)
    return week


def cmd_save(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    as_of = parse_as_of(args.as_of)
    try:
        week = _week(args, cfg, as_of)
    except ValueError as e:
        err(str(e))
        return 1
    with open_store(args) as conn:
        ctx = Ctx(conn=conn, cfg=cfg, home=homemod.resolve(args.home), as_of=as_of)
        metrics = snapshots.compute(ctx, week)
        n = snapshots.save(conn, week, metrics, now=as_of)
    if args.json:
        emit(metrics, True)
    else:
        print(f"saved {n} figures for {week}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    week = _week(args, cfg, parse_as_of(args.as_of))
    with open_store(args) as conn:
        snap = snapshots.load(conn, week)
    if snap is None:
        err(f"no snapshot for {week}; run `emh snapshot save --week {week}`")
        return 1
    emit(snap, args.json)
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    week = _week(args, cfg, parse_as_of(args.as_of))
    with open_store(args) as conn:
        this, prev = snapshots.load(conn, week), snapshots.previous(conn, week)
    if this is None:
        err(f"no snapshot for {week}")
        return 1
    rows = wk.compare(this, prev or {})
    if args.json:
        emit({"week": week, "prev_week": dates.previous_week(week), "prev_available": prev is not None,
              "rows": rows}, True)
        return 0
    out = [("metric", week, dates.previous_week(week), "change")]
    for r in rows:
        change = "—" if r["change_pct"] is None else f"{r['change_pct']:+d}%"
        out.append((r["key"], r["this_week"] if r["this_week"] is not None else "—",
                    r["prev_week"] if r["prev_week"] is not None else "—", change))
    table(out)
    return 0


def cmd_set(args: argparse.Namespace) -> int:
    try:
        dates.parse_week(args.week)
        value = json.loads(args.value)
    except ValueError as e:
        err(str(e) if "ISO week" in str(e) else f"value must be JSON (a number, list or object), got {args.value!r}")
        return 1
    with open_store(args) as conn:
        snapshots.save(conn, args.week, {args.key: value}, now=parse_as_of(args.as_of), source=snapshots.MANUAL)
    print(f"set {args.key} for {args.week}")
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("snapshot", help="weekly metric snapshots for week-over-week comparison")
    ssub = p.add_subparsers(dest="snapshot_cmd", required=True)
    for name, fn, help_ in (("save", cmd_save, "compute and store a week's figures (default: this week)"),
                            ("show", cmd_show, "print a saved week"),
                            ("compare", cmd_compare, "a saved week next to the one before")):
        sp = ssub.add_parser(name, help=help_)
        sp.add_argument("--week", help="YYYY-Www")
        sp.add_argument("--as-of", help=argparse.SUPPRESS)
        sp.add_argument("--json", action="store_true")
        sp.set_defaults(fn=fn)
    st = ssub.add_parser("set", help="record a figure no collector provides (kept across re-saves)")
    st.add_argument("--week", required=True)
    st.add_argument("key")
    st.add_argument("value", help="JSON: 12, 3.5, [..] or {..}")
    st.add_argument("--as-of", help=argparse.SUPPRESS)
    st.set_defaults(fn=cmd_set)
