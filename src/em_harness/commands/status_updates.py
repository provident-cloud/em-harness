"""`emh status-updates draft`: a plan of project health updates and the initiative rollup."""
from __future__ import annotations

import argparse

from .. import home as homemod
from ..cliutil import emit, err, load_config, open_store, parse_as_of, table
from ..plans import plan as planmod
from ..plans import status_updates as su
from .plans import parse_ttl


def cmd_draft(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    try:
        ttl = parse_ttl(args.ttl)
        with open_store(args) as conn:
            plan = su.draft(conn, cfg, now=parse_as_of(args.as_of), ttl=ttl)
    except (su.StatusUpdateError, planmod.PlanError, ValueError) as e:
        err(str(e))
        return 1
    path = planmod.write(homemod.resolve(args.home), plan)
    if args.json:
        emit({"path": str(path), "id": plan["id"], "due": plan["context"]["due"],
              "items": [{"id": i["id"], "action": i["action"], "target": i["target"], "params": i["params"],
                         "needs": i["needs"]} for i in plan["items"]],
              "decisions": plan["context"]["decisions"]}, True)
        return 0
    rows = [("project", "decision", "meaning")]
    rows += [(d["project"], d["decision"], d["meaning"]) for d in plan["context"]["decisions"]]
    table(rows)
    print(f"\nplan {plan['id']} ({plan['summary']}; due {plan['context']['due']}) -> {path}")
    print("next: fill each item's body with `emh plan edit`, review with `emh plan show`, "
          "approve each by id, then `emh apply`")
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("status-updates", help="weekly project health updates, as a plan")
    psub = p.add_subparsers(dest="status_cmd", required=True)
    d = psub.add_parser("draft", help="decide which projects get an update and write the plan")
    d.add_argument("--ttl", default="7d", help="how long the plan stays applicable (default 7d)")
    d.add_argument("--json", action="store_true")
    d.add_argument("--as-of", help=argparse.SUPPRESS)
    d.set_defaults(fn=cmd_draft)
