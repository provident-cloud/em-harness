"""`emh plan …`, `emh apply` and `emh tracker comments`: proposed writes and their execution."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .. import home as homemod
from ..cliutil import dumps, emit, err, load_config, parse_as_of, table
from ..plans import apply as applymod
from ..plans import plan as planmod


def make_writer(args: argparse.Namespace, cfg, *, dry_run: bool = False):
    """The configured tracker's writer. Tests replace this."""
    from ..collectors import CollectorContext
    from ..identity import Identity
    from ..trackers import open_writer

    ctx = CollectorContext(home=homemod.resolve(args.home), config=cfg, identity=Identity(cfg.harness))
    return open_writer(ctx, dry_run=dry_run)


def make_chat_writer(args: argparse.Namespace, cfg, *, dry_run: bool = False):
    """The chat writer for `chat_canvas` and `chat_message` items. Tests replace this."""
    from .. import secrets
    from ..collectors.http import HttpClient
    from ..publish import CHAT_API, ChatWriter
    from ..trackers import TrackerWriteError

    chat = cfg.harness.sources.chat
    if chat is None or not chat.credential:
        raise TrackerWriteError("chat items need sources.chat with a credential")
    token = secrets.resolve(chat.credential, label="sources.chat.credential")
    return ChatWriter(HttpClient(CHAT_API, headers={"Authorization": f"Bearer {token}"}), cfg=cfg,
                        dry_run=dry_run)


def writer_for(plan: dict[str, Any], args: argparse.Namespace, cfg, *, dry_run: bool = False):
    """The tracker writer, the chat writer, or both, for the actions this plan holds."""
    from ..publish import CHAT_ACTIONS, RoutingWriter

    actions = {it["action"] for it in plan["items"]}
    if not actions & CHAT_ACTIONS:
        return make_writer(args, cfg, dry_run=dry_run)
    tracker = make_writer(args, cfg, dry_run=dry_run) if actions - CHAT_ACTIONS else None
    return RoutingWriter(tracker, make_chat_writer(args, cfg, dry_run=dry_run))


def parse_ttl(text: str):
    from datetime import timedelta
    units = {"d": "days", "h": "hours", "w": "weeks"}
    if len(text) > 1 and text[-1] in units and text[:-1].isdigit():
        return timedelta(**{units[text[-1]]: int(text[:-1])})
    raise ValueError(f"--ttl expects e.g. 7d, 48h or 2w, got {text!r}")


def _load(args: argparse.Namespace) -> tuple[Path, dict[str, Any]]:
    path = planmod.resolve_path(homemod.resolve(args.home), args.plan)
    return path, planmod.load(path)


def _approver(args: argparse.Namespace) -> str | None:
    if args.by:
        return args.by
    cfg = load_config(args)
    return cfg.harness.manager.id if cfg else None


def _short(value: Any, n: int = 90) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str, sort_keys=True)
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


# ------------------------------------------------------------------ plan


def cmd_show(args: argparse.Namespace) -> int:
    try:
        path, plan = _load(args)
    except planmod.PlanError as e:
        err(str(e))
        return 1
    if args.json:
        print(dumps(plan))
        return 0
    now = parse_as_of(args.as_of)
    c = planmod.counts(plan)
    state = "EXPIRED" if planmod.expired(plan, now) else f"expires {plan['expires_at']}"
    print(f"plan {plan['id']}  skill {plan['skill']}  tracker {plan.get('tracker') or '-'}  {state}")
    if plan.get("summary"):
        print(f"  {plan['summary']}")
    print("  " + ", ".join(f"{n} {s}" for s, n in c.items() if n))
    for it in plan["items"]:
        flag = " UNTRUSTED" if planmod.untrusted(it) else ""
        print(f"\n[{it['id']}] {it['status']}{flag}  {it['action']} {it['target']}")
        if it["params"]:
            print(f"    params     {_short(it['params'], 200)}")
        if it.get("needs"):
            print(f"    needs      {', '.join(it['needs'])}")
        if it.get("rationale"):
            print(f"    why        {_short(it['rationale'], 200)}")
        for pre in it.get("preconditions") or []:
            print(f"    requires   {_short(pre)}")
        if it.get("comments_read_at"):
            print(f"    comments   read {it['comments_read_at']}")
        if it.get("approval"):
            a = it["approval"]
            print(f"    approved   by {a['by']} at {a['at']}" + (" (by id)" if a.get("explicit") else ""))
        if it.get("result"):
            print(f"    result     {it['result']['result']}: {_short(it['result'].get('detail') or '', 150)}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    h = homemod.resolve(args.home)
    now = parse_as_of(args.as_of)
    rows = [("plan", "skill", "items", "approved", "applied", "state")]
    for p in planmod.list_plans(h):
        try:
            plan = planmod.load(p)
        except planmod.PlanError as e:
            print(f"warning: {e}", file=sys.stderr)
            continue
        c = planmod.counts(plan)
        rows.append((plan["id"], plan["skill"], len(plan["items"]), c["approved"], c["applied"],
                     "expired" if planmod.expired(plan, now) else "open"))
    if len(rows) == 1:
        print(f"no plans in {planmod.plans_dir(h)}")
        return 0
    table(rows)
    return 0


def cmd_create(args: argparse.Namespace) -> int:
    raw_text = sys.stdin.read() if args.items == "-" else Path(args.items).read_text()
    try:
        raw = json.loads(raw_text)
    except json.JSONDecodeError as e:
        err(f"items: not valid JSON ({e})")
        return 1
    body = raw if isinstance(raw, dict) else {"items": raw}
    cfg = load_config(args)
    tracker = cfg.harness.sources.tracker.kind if cfg and cfg.harness.sources.tracker else None
    try:
        plan = planmod.new_plan(args.skill, body.get("items") or [], now=parse_as_of(args.as_of),
                                ttl=parse_ttl(args.ttl), tracker=tracker,
                                summary=args.summary or body.get("summary") or "", context=body.get("context"))
    except (planmod.PlanError, ValueError) as e:
        err(str(e))
        return 1
    path = planmod.write(homemod.resolve(args.home), plan)
    if args.json:
        emit({"path": str(path), "id": plan["id"], "items": len(plan["items"])}, True)
    else:
        print(f"plan {plan['id']}: {len(plan['items'])} item(s) -> {path}")
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    by = _approver(args)
    if not by:
        err("no approver: pass --by or fix the config so manager.id can be read")
        return 1
    try:
        path, plan = _load(args)
        done, held, unfilled = planmod.approve(plan, args.items, by=by, now=parse_as_of(args.as_of))
    except planmod.PlanError as e:
        err(str(e))
        return 1
    planmod.save(path, plan)
    print(f"approved {len(done)} item(s) by {by}" + (f": {', '.join(done)}" if done else ""))
    if held:
        print(f"not approved (derived from untrusted text; name each with --items after reading it): "
              f"{', '.join(held)}")
    if unfilled:
        print(f"not approved (still need filling in with `emh plan edit`): {', '.join(unfilled)}")
    return 0


def _value(text: str) -> Any:
    if text.startswith("@"):
        return Path(text[1:]).read_text()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def cmd_edit(args: argparse.Namespace) -> int:
    sets: dict[str, Any] = {}
    for pair in args.set:
        key, sep, val = pair.partition("=")
        if not sep or not key:
            err(f"--set expects key=value, got {pair!r}")
            return 1
        try:
            sets[key] = _value(val)
        except OSError as e:
            err(f"--set {key}: {e}")
            return 1
    try:
        path, plan = _load(args)
        it = planmod.edit(plan, args.item, sets)
    except planmod.PlanError as e:
        err(str(e))
        return 1
    planmod.save(path, plan)
    left = f"; still needs {', '.join(it['needs'])}" if it["needs"] else ""
    print(f"edited {it['id']} ({', '.join(sorted(sets))}); approval cleared{left}")
    return 0


# ------------------------------------------------------------------ apply


def cmd_apply(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    try:
        path, plan = _load(args)
    except planmod.PlanError as e:
        err(str(e))
        return 1
    tracker = cfg.harness.sources.tracker
    if plan.get("tracker") and tracker and plan["tracker"] != tracker.kind:
        err(f"plan was drafted for {plan['tracker']} but sources.tracker is {tracker.kind}")
        return 1
    from ..secrets import SecretError
    from ..trackers import TrackerWriteError
    su = cfg.harness.cadence.status_updates
    h = homemod.resolve(args.home)
    try:
        writer = writer_for(plan, args, cfg, dry_run=args.dry_run)
        outcomes = applymod.apply(plan, None if args.dry_run else path, writer, now=parse_as_of(args.as_of),
                                  dry_run=args.dry_run, only=args.items,
                                  include_unapproved=args.include_unapproved,
                                  never_post=su.never_post if su else (),
                                  log=None if args.dry_run else applymod.MutationLog(h.db_path))
    except (planmod.PlanError, SecretError, TrackerWriteError) as e:  # before any item ran
        err(str(e))
        return 1
    if args.json:
        emit([vars(o) for o in outcomes], True)
    else:
        for o in outcomes:
            print(f"[{o.item_id}] {o.result:<8} {o.action} {o.target}" + (f"  {_short(o.detail, 160)}" if o.detail else ""))
            if args.dry_run:
                for r in o.requests:
                    print(f"    {r['method']} {r['url']}")
                    if r.get("json") is not None:
                        print("    " + json.dumps(r["json"], indent=2, sort_keys=True).replace("\n", "\n    "))
        tally: dict[str, int] = {}
        for o in outcomes:
            tally[o.result] = tally.get(o.result, 0) + 1
        mode = "dry run, nothing sent" if args.dry_run else "applied"
        print(f"\n{mode}: " + (", ".join(f"{n} {r}" for r, n in sorted(tally.items())) or "no items selected"))
    return 1 if any(o.result in ("error", "refused") for o in outcomes) else 0


# ------------------------------------------------------------------ tracker


def cmd_comments(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    if bool(args.plan) != bool(args.item):
        err("--plan and --item go together")
        return 1
    from ..trackers import TrackerWriteError
    from ..collectors.http import HttpError, TransportError
    from ..secrets import SecretError
    now = parse_as_of(args.as_of)
    try:
        if args.plan:
            path, plan = _load(args)
            it = planmod.item(plan, args.item)
            if it["target"].casefold() != args.issue.casefold():
                err(f"item {it['id']} targets {it['target']}, not {args.issue}")
                return 1
        comments = make_writer(args, cfg).get_comments(args.issue)
    except (planmod.PlanError, TrackerWriteError, HttpError, TransportError, SecretError) as e:
        err(str(e))
        return 1
    if args.plan:
        planmod.stamp_comments(plan, args.item, now)
        planmod.save(path, plan)
    if args.json:
        emit({"issue": args.issue, "read_at": now, "comments": comments}, True)
    else:
        print(f"{args.issue}: {len(comments)} comment(s), read live at {now.isoformat()}")
        for c in comments:
            who = c["author_id"] or c["author_raw"] or "unknown"
            mine = " (yours)" if c["own"] else ""
            print(f"\n  {c['id']}  {c['created_at']}  {who}{mine}")
            for line in (c["body"] or "").splitlines() or [""]:
                print(f"    {line}")
    if args.plan:
        print(f"stamped {args.item} in {plan['id']}: comments read", file=sys.stderr)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("plan", help="proposed writes: show, list, create, approve, edit")
    psub = p.add_subparsers(dest="plan_cmd", required=True)

    sh = psub.add_parser("show", help="print a plan and every item's state")
    sh.add_argument("plan", help="a plan file path or id")
    sh.add_argument("--json", action="store_true")
    sh.add_argument("--as-of", help=argparse.SUPPRESS)
    sh.set_defaults(fn=cmd_show)

    ls = psub.add_parser("list", help="plans in the instance home")
    ls.add_argument("--as-of", help=argparse.SUPPRESS)
    ls.set_defaults(fn=cmd_list)

    cr = psub.add_parser("create", help="write a plan from a JSON list of items")
    cr.add_argument("--skill", required=True)
    cr.add_argument("--items", required=True, metavar="FILE", help="JSON file, or - for stdin")
    cr.add_argument("--summary")
    cr.add_argument("--ttl", default="7d", help="how long the plan stays applicable (default 7d)")
    cr.add_argument("--json", action="store_true")
    cr.add_argument("--as-of", help=argparse.SUPPRESS)
    cr.set_defaults(fn=cmd_create)

    ap = psub.add_parser("approve", help="approve items (untrusted items only by id)")
    ap.add_argument("plan")
    ap.add_argument("--items", nargs="+", metavar="ID", help="approve only these (required for untrusted items)")
    ap.add_argument("--by", help="approver (default: manager.id)")
    ap.add_argument("--as-of", help=argparse.SUPPRESS)
    ap.set_defaults(fn=cmd_approve)

    ed = psub.add_parser("edit", help="fill or change an item's params; withdraws its approval")
    ed.add_argument("plan")
    ed.add_argument("--item", required=True)
    ed.add_argument("--set", action="append", default=[], required=True, metavar="KEY=VALUE",
                    help="a JSON value, plain text, or @file to read the text from")
    ed.set_defaults(fn=cmd_edit)

    a = sub.add_parser("apply", help="execute a plan's approved items")
    a.add_argument("plan")
    a.add_argument("--dry-run", action="store_true", help="read live, print each request, send no write")
    a.add_argument("--items", nargs="+", metavar="ID", help="only these items")
    a.add_argument("--include-unapproved", action="store_true", help="with --dry-run: preview every item")
    a.add_argument("--json", action="store_true")
    a.add_argument("--as-of", help=argparse.SUPPRESS)
    a.set_defaults(fn=cmd_apply)

    t = sub.add_parser("tracker", help="live tracker reads")
    tsub = t.add_subparsers(dest="tracker_cmd", required=True)
    cm = tsub.add_parser("comments", help="read an issue's comments live (and stamp a plan item)")
    cm.add_argument("issue")
    cm.add_argument("--plan", help="stamp this plan's item as having read the comments")
    cm.add_argument("--item")
    cm.add_argument("--json", action="store_true")
    cm.add_argument("--as-of", help=argparse.SUPPRESS)
    cm.set_defaults(fn=cmd_comments)
