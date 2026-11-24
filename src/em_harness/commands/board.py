"""`emh board`: the project board from the store."""
from __future__ import annotations

import argparse

from .. import board as bd
from ..cliutil import emit, open_store, table


def cmd_board(args: argparse.Namespace) -> int:
    with open_store(args, read_only=True) as conn:
        board = bd.build(conn, group=args.group, include_closed=args.all)
    if args.format == "json":
        emit(board, True)
        return 0
    if args.format == "md":
        print(bd.markdown(board, args.by, args.accuracy), end="")
        return 0
    if not board["projects"]:
        print("no projects in the store" + (f" for group {args.group!r}" if args.group else "")
              + "; run `emh collect tracker`")
    for title, rows in bd.sections(board["projects"], args.by) if board["projects"] else ():
        if title:
            print(f"\n== {title}")
        table([bd.COLUMNS] + [bd.cells(r) for r in rows])
    if args.accuracy:
        print("\n== estimate accuracy (completed projects; positive = late)")
        if board["accuracy"]:
            table([("owner", "project", "original", "completed", "days late", "moves")] +
                  [(a["owner"] or "-", a["name"], a["first_target_date"], a["completed_on"], a["accuracy_days"],
                    a["target_date_moves"] if a["target_date_moves"] is not None else "-")
                   for a in board["accuracy"]])
        b = board["baseline"]
        print(f"baseline: {b['projects']} project(s), median {b['median_days_late']} day(s) late, "
              f"mean {b['mean_days_late']}, {b['on_time_or_early']} on time or early, {b['late']} late")
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("board", help="project board: owner, status, %% complete, target vs original, slip, open items")
    p.add_argument("--group", help="only projects in this groups.yaml group")
    p.add_argument("--by", choices=bd.GROUP_BY, default="none", help="section the board (default none: by RAG order)")
    p.add_argument("--all", action="store_true", help="include completed and canceled projects")
    p.add_argument("--accuracy", action="store_true", help="add the estimate-accuracy table and baseline")
    p.add_argument("--format", choices=("table", "md", "json"), default="table")
    p.set_defaults(fn=cmd_board)
