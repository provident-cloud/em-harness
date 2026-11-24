"""`emh radar record|runs`: remember what a radar run showed, so later runs can diff."""
from __future__ import annotations

import argparse
import sys

from .. import bookkeeping as bk
from .. import home as homemod
from ..cliutil import emit, err, load_config, open_store, parse_as_of, table
from ..context import radar
from ..context.base import Ctx
from ..notes import intake


def cmd_record(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    h = homemod.resolve(args.home)
    with open_store(args) as conn:
        report = intake.sync(conn, h, cfg.harness.cadence.timezone)
        for b in report.bad_lines:
            print(f"warning: skipped note {b}", file=sys.stderr)
        ctx = Ctx(conn=conn, cfg=cfg, home=h, as_of=parse_as_of(args.as_of))
        try:
            row = bk.radar_record(conn, mode=args.mode, items=radar.current_items(ctx), now=ctx.as_of,
                                  local_date=ctx.today, brief_path=args.brief)
        except bk.BookkeepingError as e:
            err(str(e))
            return 1
    if args.json:
        emit(row, True)
    else:
        print(f"recorded {row['id']} with {len(row['items'])} scored item(s)")
    return 0


def cmd_runs(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    with open_store(args) as conn:
        rows = bk.radar_runs(conn, mode=args.mode, as_of=parse_as_of(args.as_of))[: args.limit]
    if args.json:
        emit(rows, True)
    elif not rows:
        print("no radar runs recorded")
    else:
        table([("id", "mode", "date", "items", "brief")] +
              [(r["id"], r["mode"], r["local_date"], len(r["items"]), r["brief_path"] or "-") for r in rows])
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("radar", help="record radar runs so check and close can diff against the scan")
    rsub = p.add_subparsers(dest="radar_cmd", required=True)
    r = rsub.add_parser("record", help="store the items a scan (or check, close, review) showed right now")
    r.add_argument("--mode", choices=bk.RADAR_MODES, default="scan")
    r.add_argument("--brief", help="path of the brief written for this run")
    r.set_defaults(fn=cmd_record)
    ls = rsub.add_parser("runs", help="recorded runs, newest first")
    ls.add_argument("--mode", choices=bk.RADAR_MODES)
    ls.add_argument("--limit", type=int, default=20)
    ls.set_defaults(fn=cmd_runs)
    for x in (r, ls):
        x.add_argument("--json", action="store_true")
        x.add_argument("--as-of", help=argparse.SUPPRESS)
