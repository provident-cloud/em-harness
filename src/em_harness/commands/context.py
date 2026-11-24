"""`emh context <skill>` and `emh backlog score|watch|run|item`."""
from __future__ import annotations

import argparse
import sys

from .. import bookkeeping as bk
from .. import home as homemod
from ..cliutil import dumps, emit, err, load_config, open_store, parse_as_of, table
from ..context import backlog, capacity, one_on_one, radar, ritual, team_weekly, weekly_win
from ..context.base import Ctx, plain
from ..context.render import markdown
from ..notes import intake
from ..scoring import backlog as blscore
from ..scoring.backlog import ScoreError

SKILLS = ("radar", "backlog", "capacity", "group-board", "one-on-one", "team-weekly", "weekly-win", "ritual")


def build(ctx: Ctx, args: argparse.Namespace) -> dict:
    skill = args.skill
    if skill == "radar":
        return radar.build(ctx, args.mode or "scan")
    if skill == "backlog":
        return backlog.build(ctx, args.mode or "triage", args.capacity)
    if skill == "capacity":
        return capacity.build(ctx)
    if skill == "group-board":
        return capacity.build_group_board(ctx)
    if skill == "one-on-one":
        if not args.member:
            raise ValueError("one-on-one needs --member <id> or --member all")
        return one_on_one.build(ctx, args.member)
    if skill == "team-weekly":
        return team_weekly.build(ctx, args.week)
    if skill == "weekly-win":
        return weekly_win.build(ctx, args.week)
    return ritual.build(ctx, args.mode or "kickoff", args.group)


def cmd_context(args: argparse.Namespace) -> int:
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
            doc = build(ctx, args)
        except ValueError as e:
            err(str(e))
            return 1
    if args.format == "json":
        print(dumps(plain(doc)))
    else:
        print(markdown(doc), end="")
    return 0


def cmd_score(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    now = parse_as_of(args.as_of)
    with open_store(args) as conn:
        item = conn.execute("SELECT created_at FROM work_items WHERE key = ? ORDER BY updated_at DESC LIMIT 1",
                            [args.key]).fetchone()
        if item is None and not args.allow_unknown:
            err(f"no work item {args.key} in the store (collect first, or pass --allow-unknown)")
            return 1
        try:
            row = backlog.save_score(conn, cfg.harness, key=args.key, impact=args.impact, urgency=args.urgency,
                                     alignment=args.alignment, effort=args.effort,
                                     created_at=item[0] if item else None, now=now, agent_ready=args.agent_ready,
                                     classification=args.classification, stakeholder=args.stakeholder,
                                     override=args.override, source=args.source)
        except ScoreError as e:
            err(str(e))
            return 1
        row["watch"] = _auto_watch(conn, cfg.harness, args, row, now)
    if args.json:
        emit(row, True)
    else:
        b = row["breakdown"]
        print(f"{args.key} score {row['score']} (impact {b['impact']} x urgency {b['urgency']} x alignment "
              f"{b['alignment']} / effort {b['effort']} x decay {b['decay']})"
              + (" [override]" if row["override"] is not None else "")
              + (" [flagged for review]" if row["flagged_for_review"] else "")
              + (f" [watch: {row['watch']['reason']}]" if row["watch"] else ""))
    return 0


def _auto_watch(conn, h, args, row, now):
    """Put a scored item on the watch list when a watch rule fires."""
    who = blscore.stakeholder_match(args.stakeholder or "", h.stakeholders) if args.stakeholder else None
    hit = blscore.watch_reason(score=row["score"], impact=args.impact, urgency=args.urgency,
                               classification=args.classification, tier_rank=who and who["tier_rank"],
                               threshold=h.scoring.backlog.watch_score_threshold)
    if hit is None:
        return None
    title = conn.execute("SELECT title FROM work_items WHERE key = ? ORDER BY updated_at DESC LIMIT 1",
                         [args.key]).fetchone()
    bk.watch_add(conn, args.key, now=now, added_by="auto", title=title[0] if title else None,
                 reason=hit["reason"], radar_force=hit["force"], score_hint=hit["score_hint"])
    return hit


def _store_cmd(fn):
    """Run fn(conn, cfg, now, args) on the store; BookkeepingError -> exit 1."""
    def run(args: argparse.Namespace) -> int:
        cfg = load_config(args)
        if cfg is None:
            return 1
        with open_store(args) as conn:
            try:
                return fn(conn, cfg, parse_as_of(getattr(args, "as_of", None)), args)
            except bk.BookkeepingError as e:
                err(str(e))
                return 1
    return run


def _watch_add(conn, cfg, now, args):
    row = bk.watch_add(conn, args.key, now=now, added_by="manual", title=args.title, reason=args.reason,
                       radar_force=args.force, score_hint=args.hint, related=args.related or [], note=args.note)
    emit(row, True) if args.json else print(f"{'added' if row['created'] else 'updated'} {args.key} "
                                            f"({row['added_by']}, {row['radar_force']} {row['score_hint']})")
    return 0


def _watch_remove(conn, cfg, now, args):
    old = bk.watch_remove(conn, args.key, by="auto" if args.auto else "manual")
    emit(old, True) if args.json else print(f"removed {args.key}")
    return 0


def _watch_list(conn, cfg, now, args):
    rows = bk.watch_list(conn)
    if args.json:
        emit(rows, True)
    elif not rows:
        print("watch list is empty")
    else:
        table([("key", "by", "force", "hint", "state", "reason")] +
              [(r["key"], r["added_by"], r["radar_force"], r["score_hint"], r["state"] or "-", r["reason"] or "-")
               for r in rows])
    return 0


def _watch_prune(conn, cfg, now, args):
    out = bk.watch_prune(conn, dry_run=args.dry_run)
    if args.json:
        emit(out, True)
    else:
        print(f"Watch list: {out['checked']} checked, {len(out['removed'])} removed"
              f"{' (dry run)' if args.dry_run else ''}, {out['active']} active"
              + (f"; removed {', '.join(out['removed'])}" if out["removed"] else "")
              + (f"; closed but added by hand: {', '.join(out['kept_manual_closed'])}"
                 if out["kept_manual_closed"] else ""))
    return 0


def _run_record(conn, cfg, now, args):
    row = bk.run_record(conn, mode=args.mode, now=now, status=args.status, dry_run=args.dry_run, model=args.model,
                        processed=args.processed, deferred=args.deferred or [], plan_id=args.plan,
                        report_path=args.report, summary=args.summary,
                        started_at=parse_as_of(args.started) if args.started else None)
    emit(row, True) if args.json else print(f"recorded {row['id']}")
    return 0


def _run_last(conn, cfg, now, args):
    row = bk.run_last(conn, None if args.mode == "any" else args.mode, as_of=now)
    if args.json:
        emit(row, True)
    elif row is None:
        print(f"no {args.mode} run recorded")
    else:
        print(f"{row['id']}: {row['status']}{' (dry run)' if row['dry_run'] else ''}, {row['processed']} item(s), "
              f"finished {row['finished_at']:%Y-%m-%d %H:%M} UTC" + (f", model {row['model']}" if row["model"] else ""))
    return 0


def _item(conn, cfg, now, args):
    """One item as the store knows it: the row, its score and watch entry."""
    rows = conn.execute("SELECT * FROM work_items WHERE key = ? ORDER BY updated_at DESC LIMIT 1", [args.key])
    cols = [d[0] for d in rows.description]
    item = rows.fetchone()
    if item is None:
        err(f"no work item {args.key} in the store (collect first)")
        return 1
    item = dict(zip(cols, item))
    sc = conn.execute("SELECT * FROM backlog_scores WHERE key = ?", [args.key])
    scols = [d[0] for d in sc.description]
    score = sc.fetchone()
    score = dict(zip(scols, score)) if score else None
    ready_label = cfg.harness.labels.get("agent_ready")
    out = {"item": {k: item[k] for k in ("key", "title", "state", "state_category", "state_type", "assignee_id",
                                         "labels", "project", "team_key", "priority", "estimate", "due_date",
                                         "url", "created_at", "updated_at") if k in item},
           "score": score, "watch": bk.watch_get(conn, args.key),
           "agent_ready": bool((score and score["agent_ready"]) or (ready_label and ready_label in (item.get("labels") or []))),
           "readiness_basis": "score" if score else ("label" if ready_label else "none")}
    emit(out, args.json)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("context", help="pre-computed inputs a skill narrates from")
    p.add_argument("skill", choices=SKILLS)
    p.add_argument("--mode", help="radar: scan|check|close|review|standup; backlog: triage|health|plan|review; ritual: kickoff|sync|wrapup")
    p.add_argument("--week", help="team-weekly, weekly-win: YYYY-Www (default this week)")
    p.add_argument("--member", help="one-on-one: roster id or handle, or all")
    p.add_argument("--group", help="ritual sync: group name (or part of it)")
    p.add_argument("--capacity", type=float, help="backlog plan: engineer-weeks available")
    p.add_argument("--format", choices=["md", "json"], default="md")
    p.add_argument("--as-of", help="build as of this instant (ISO); default now")
    p.set_defaults(fn=cmd_context)

    b = sub.add_parser("backlog", help="backlog scores the gardener records")
    bsub = b.add_subparsers(dest="backlog_cmd", required=True)
    s = bsub.add_parser("score", help="store the factor judgments for an item; code computes the score")
    s.add_argument("key")
    s.add_argument("--impact", type=int, required=True, help="1-5")
    s.add_argument("--urgency", type=int, required=True, help="1-5")
    s.add_argument("--alignment", type=int, required=True, help="1-3")
    s.add_argument("--effort", type=int, required=True, help="1-5")
    s.add_argument("--agent-ready", action="store_true")
    s.add_argument("--classification", choices=["bug", "feature", "tech_debt", "operational"])
    s.add_argument("--stakeholder")
    s.add_argument("--override", type=float, help="a person's score; wins over the computed one")
    s.add_argument("--source", default="manual")
    s.add_argument("--allow-unknown", action="store_true", help=argparse.SUPPRESS)
    s.add_argument("--as-of", help=argparse.SUPPRESS)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_score)

    w = bsub.add_parser("watch", help="items radar keeps scoring until they close")
    wsub = w.add_subparsers(dest="watch_cmd", required=True)
    wa = wsub.add_parser("add", help="add or update an entry by hand (kept until removed by hand)")
    wa.add_argument("key")
    wa.add_argument("--title")
    wa.add_argument("--reason")
    wa.add_argument("--force", default="risk", help="radar force the hint loads first (default risk)")
    wa.add_argument("--hint", type=int, default=6, help="starting radar score 0-15 (default 6)")
    wa.add_argument("--related", action="append", help="related item key (repeatable)")
    wa.add_argument("--note")
    wa.set_defaults(fn=_store_cmd(_watch_add))
    wr = wsub.add_parser("remove", help="take an entry off")
    wr.add_argument("key")
    wr.add_argument("--auto", action="store_true", help="an automatic removal: refuses entries added by hand")
    wr.set_defaults(fn=_store_cmd(_watch_remove))
    wl = wsub.add_parser("list", help="entries with the item's current state")
    wl.set_defaults(fn=_store_cmd(_watch_list))
    wp = wsub.add_parser("prune", help="drop auto entries whose item is done or canceled")
    wp.add_argument("--dry-run", action="store_true")
    wp.set_defaults(fn=_store_cmd(_watch_prune))
    for x in (wa, wr, wl, wp):
        x.add_argument("--json", action="store_true")
        x.add_argument("--as-of", help=argparse.SUPPRESS)

    r = bsub.add_parser("run", help="the gardener's run log")
    rsub = r.add_subparsers(dest="run_cmd", required=True)
    rr = rsub.add_parser("record", help="record a finished gardener run (zero-item runs too)")
    rr.add_argument("--mode", choices=bk.RUN_MODES, default="triage")
    rr.add_argument("--status", choices=bk.RUN_STATUS, default="ok")
    rr.add_argument("--dry-run", action="store_true")
    rr.add_argument("--model", help="model tier the run used")
    rr.add_argument("--processed", type=int, default=0)
    rr.add_argument("--deferred", action="append", help="item left for a stronger model (repeatable)")
    rr.add_argument("--plan", help="plan id the run proposed")
    rr.add_argument("--report", help="path of the run's full report")
    rr.add_argument("--summary")
    rr.add_argument("--started", help="ISO start time (default: now)")
    rr.set_defaults(fn=_store_cmd(_run_record))
    rl = rsub.add_parser("last", help="the newest run of a mode")
    rl.add_argument("--mode", choices=(*bk.RUN_MODES, "any"), default="triage")
    rl.set_defaults(fn=_store_cmd(_run_last))
    for x in (rr, rl):
        x.add_argument("--json", action="store_true")
        x.add_argument("--as-of", help=argparse.SUPPRESS)

    it = bsub.add_parser("item", help="one item: store row, score, watch entry and agent readiness")
    it.add_argument("key")
    it.add_argument("--json", action="store_true")
    it.set_defaults(fn=_store_cmd(_item))
