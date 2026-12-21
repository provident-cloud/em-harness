"""`emh publish <file> --to file|slack-canvas`: check and publish the weekly report.

Never posts. A canvas becomes a plan item to approve and apply; a file is written
into the instance home. Both save the week's snapshot with where it was published.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .. import dates, snapshots
from .. import home as homemod
from .. import publish as pub
from ..cliutil import emit, err, load_config, open_store, parse_as_of
from ..context.base import Ctx
from ..context.team_weekly import BLOG_SECTIONS
from ..plans import plan as planmod


def _findings(text: str, args, cfg) -> list[pub.Finding]:
    if args.format != "blog":
        return pub.check(text)
    return pub.check(text, sections=BLOG_SECTIONS, max_themes=cfg.harness.scoring.weekly.max_themes)


def _print_findings(findings: list[pub.Finding]) -> None:
    for f in findings:
        print(f"{f.level}: {f.message}", file=sys.stderr)


def _save_snapshot(args, cfg, week: str, extra: dict) -> int:
    as_of = parse_as_of(args.as_of)
    with open_store(args) as conn:
        ctx = Ctx(conn=conn, cfg=cfg, home=homemod.resolve(args.home), as_of=as_of)
        n = snapshots.save(conn, week, snapshots.compute(ctx, week), now=as_of)
        snapshots.save(conn, week, extra, now=as_of, source=snapshots.MANUAL)
    return n


def cmd_publish(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    try:
        text = Path(args.file).read_text(encoding="utf-8")
    except OSError as e:
        err(str(e))
        return 1
    if not text.strip():
        err(f"{args.file} is empty")
        return 1
    as_of = parse_as_of(args.as_of)
    try:
        week = args.week or dates.iso_week(dates.local_date(as_of, cfg.harness.cadence.timezone))
        dates.parse_week(week)
    except ValueError as e:
        err(str(e))
        return 1
    findings = _findings(text, args, cfg)
    errors = [f for f in findings if f.level == "error"]
    if args.check:
        if args.json:
            emit({"week": week, "words": pub.words(text), "findings": [vars(f) for f in findings]}, True)
        else:
            _print_findings(findings)
            print(f"check: {len(errors)} error(s), {len(findings) - len(errors)} warning(s); {pub.words(text)} words")
        return 1 if errors else 0
    if args.draft and args.to != "file":
        err("--draft goes with --to file")
        return 1
    _print_findings(findings)
    if errors and not args.draft and not args.force:
        err("fix the errors above (or pass --force to publish anyway); nothing was published")
        return 1

    h = homemod.resolve(args.home)
    out_dir = pub.output_dir(h, cfg)
    out_dir.mkdir(parents=True, exist_ok=True)
    title = args.title or pub.default_title(cfg.harness.team.name, week)
    result: dict = {"week": week, "title": title, "words": pub.words(text)}

    if args.to == "file":
        dest = out_dir / (f"{week}-draft.md" if args.draft else f"{week}.md")
        dest.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
        result["path"] = str(dest)
        if not args.draft:
            _save_snapshot(args, cfg, week, {"published": True, "published_via": "file", "published_file": str(dest),
                                             "published_at": as_of.isoformat(), "published_title": title,
                                             "published_words": result["words"]})
            result["snapshot"] = week
    else:
        try:
            channel = pub.canvas_channel(cfg, pub.NO_CHANNEL if args.no_channel else args.channel)
        except ValueError as e:
            err(str(e))
            return 1
        target = channel.key if channel else pub.NO_CHANNEL
        body = pub.canvas_markdown(text)
        copy = out_dir / f"{week}-canvas.md"
        copy.write_text(body, encoding="utf-8")
        item = {"action": "chat_canvas", "target": target, "params": {"title": title, "body": body},
                "rationale": f"weekly report for {week}",
                "provenance": {"derived_from_untrusted_text": True},
                "evidence": {"source_file": str(Path(args.file).resolve()), "canvas_copy": str(copy),
                             "words": result["words"]}}
        plan = planmod.new_plan("publish", [item], now=as_of, summary=f"canvas: {title}",
                                context={"week": week})
        path = planmod.write(h, plan)
        result.update(path=str(copy), plan=plan["id"], plan_path=str(path), channel=channel.key if channel else None)
        _save_snapshot(args, cfg, week, {"published": False, "published_via": f"plan:{plan['id']}",
                                         "published_file": str(copy), "published_title": title,
                                         "published_words": result["words"]})
        result["snapshot"] = week
    if args.json:
        emit(result, True)
        return 0
    if args.to == "file":
        print(f"{'draft saved' if args.draft else 'published'}: {result['path']} ({result['words']} words)")
        if not args.draft:
            print(f"snapshot saved for {week}")
    else:
        print(f"canvas ready for review: plan {result['plan']} -> "
              + (f"channel {result['channel']}" if result["channel"] else "no channel"))
        print(f"  copy {result['path']} ({result['words']} words); snapshot saved for {week}")
        print(f"  next: emh plan show {result['plan']}, then emh plan approve {result['plan']} --items i1, "
              f"then emh apply {result['plan']}")
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("publish", help="check a weekly report and publish it to a file, or plan a canvas")
    p.add_argument("file", help="the Markdown report")
    p.add_argument("--to", choices=["file", "slack-canvas"], default="file")
    p.add_argument("--week", help="YYYY-Www (default this week)")
    p.add_argument("--format", choices=["blog", "other"], default="blog",
                   help="blog checks the section skeleton, theme cap and word budget")
    p.add_argument("--title", help="default: '<team> — Week of MM/DD'")
    where = p.add_mutually_exclusive_group()
    where.add_argument("--channel", help="slack-canvas: chat channel key (default: the first chat publish target, "
                                         "else no channel)")
    where.add_argument("--no-channel", action="store_true",
                       help="slack-canvas: create the canvas without attaching it to a channel")
    p.add_argument("--draft", action="store_true", help="with --to file: save as the week's draft; no snapshot")
    p.add_argument("--check", action="store_true", help="only run the checks; write nothing")
    p.add_argument("--force", action="store_true", help="publish despite check errors")
    p.add_argument("--as-of", help=argparse.SUPPRESS)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_publish)
