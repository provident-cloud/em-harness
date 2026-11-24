"""`emh context one-on-one --member <id>|all`: 1:1 prep from the store.

Single member: throughput over scoring.member.window_days, highlights that met a
threshold, work in flight, concerns (each strictly past its threshold) with the
evidence a question needs, question seeds in priority order, and the open action
items and themes of the latest summarized private 1:1 (never the transcript).

all: one row per active member with counts, concerns and a status:
    concern_no_output  concerns and nothing shipped in the window
    concern            concerns, some output
    clean              no concerns, some output
    quiet              no concerns, nothing shipped (a soft check-in)
"""
from __future__ import annotations

from typing import Any

from ..notes import one_on_one as ooo
from . import common
from .base import Ctx, envelope, short


def _concerns(ctx: Ctx, changes: list[dict[str, Any]], in_flight: list[dict[str, Any]]) -> dict[str, list]:
    m = ctx.h.scoring.member
    return {
        "changes_requested": [c for c in changes if c["status"] == "changes_requested"
                              and c["age_days"] > m.changes_requested_days],
        "stale_draft": [c for c in changes if c["status"] == "draft" and c["age_days"] > m.stale_draft_days],
        "ancient_change": [c for c in changes if c["age_days"] > m.ancient_change_days],
        "false_wip": [i for i in in_flight if i["category"] == "in_progress" and i["state"] not in m.ready_states
                      and i["idle_days"] > m.false_wip_days],
        "stale_ready": [i for i in in_flight if i["state"] in m.ready_states and i["idle_days"] > m.stale_ready_days],
    }


def _member(ctx: Ctx, member: str, full: bool = True) -> dict[str, Any]:
    m = ctx.h.scoring.member
    since = ctx.days_ago(m.window_days)
    merged = ctx.rows("SELECT repo, number, title, merged_at, additions, deletions, url FROM code_merged "
                      "WHERE author_id = ? AND merged_at >= ? ORDER BY merged_at DESC, repo, number", member, since) \
        if ctx.table_state("code_merged")[0] else []
    done = ctx.rows("SELECT key, title, completed_at, labels, url FROM work_items WHERE assignee_id = ? "
                    "AND state_type = 'completed' AND completed_at >= ? ORDER BY completed_at DESC, key", member, since) \
        if ctx.table_state("work_items")[0] else []
    started = ctx.rows("SELECT key, title, state, state_category, updated_at, url FROM work_items WHERE assignee_id = ? "
                       "AND state_type = 'started' ORDER BY updated_at DESC, key", member) \
        if ctx.table_state("work_items")[0] else []
    rank = {s: i for i, s in enumerate(["In Progress", "In Review", *m.ready_states])}
    in_flight = sorted(({"key": i["key"], "title": short(i["title"]), "state": i["state"], "category": i["state_category"],
                         "idle_days": (ctx.as_of - i["updated_at"]).days if i["updated_at"] else None, "url": i["url"]}
                        for i in started), key=lambda i: (rank.get(i["state"], 99), i["idle_days"] or 0, i["key"]))
    changes = common.open_changes(ctx, [member]) if ctx.table_state("code_reviews")[0] else []
    concerns = _concerns(ctx, changes, in_flight)
    repos_7d = sorted({r["repo"] for r in merged if r["merged_at"] >= ctx.days_ago(m.cross_stack_days)})
    fix_words = [w.lower() for w in m.fix_keywords]
    fix_labels = {ctx.label("bug")} - {None}
    highlights = {
        "cross_stack": repos_7d if len(repos_7d) >= m.cross_stack_repos else [],
        "large_changes": [f"{r['repo']}#{r['number']} (+{r['additions']})" for r in merged
                          if (r["additions"] or 0) > m.large_change_lines],
        "fixes": [f"{r['repo']}#{r['number']}" for r in merged if any(w in (r["title"] or "").lower() for w in fix_words)]
        + [d["key"] for d in done if fix_labels & set(d["labels"] or [])],
        "high_wip": len(started) if len(started) >= m.high_wip else None,
    }
    out: dict[str, Any] = {
        "member": member,
        "throughput": {"window_days": m.window_days, "merged": len(merged),
                       "repos": len({r["repo"] for r in merged}), "items_done": len(done),
                       "max_additions": max((r["additions"] or 0 for r in merged), default=0)},
        "concerns": concerns,
        "concern_count": sum(len(v) for v in concerns.values()),
        "wip": len(started),
    }
    last = ooo.latest(ctx.home, member, today=ctx.today)
    if not full:
        out["highlights"] = {"large_changes": highlights["large_changes"]}
        out["last_one_on_one"] = last and {"date": last["date"], "days_ago": last["days_ago"],
                                           "open_action_items": len(last["open_action_items"])}
        return out
    out.update({
        "merged": [{"repo": r["repo"], "number": r["number"], "title": short(r["title"], 65), "merged_at": r["merged_at"],
                    "additions": r["additions"], "deletions": r["deletions"]} for r in merged],
        "done": [{"key": d["key"], "title": short(d["title"]), "completed_at": d["completed_at"], "labels": d["labels"]}
                 for d in done],
        "in_flight": in_flight, "open_changes": changes, "highlights": highlights, "last_one_on_one": last,
    })
    out["question_seeds"] = _questions(out)
    out["tracker_join_ok"] = bool(ctx.rows("SELECT 1 FROM work_items WHERE assignee_id = ? LIMIT 1", member)) \
        if ctx.table_state("work_items")[0] else None
    return out


def _questions(card: dict[str, Any]) -> list[dict[str, Any]]:
    """Seeds in priority order, at most five; the skill words them."""
    seeds: list[dict[str, Any]] = []
    for a in (card["last_one_on_one"] or {}).get("open_action_items", []):
        seeds.append({"kind": "action_item", "ref": a["text"], "owner": a["owner"]})
    for kind, rows in card["concerns"].items():
        for r in rows:
            ref = f"{r['repo']}#{r['number']}" if "repo" in r else r["key"]
            seeds.append({"kind": kind, "ref": ref, "days": r.get("age_days", r.get("idle_days"))})
    t = card["throughput"]
    if t["merged"] == 0 and t["items_done"] == 0:
        seeds.append({"kind": "no_output", "ref": f"{t['window_days']}d"})
    if card["highlights"]["high_wip"]:
        seeds.append({"kind": "high_wip", "ref": str(card["highlights"]["high_wip"])})
    if card["highlights"]["cross_stack"]:
        seeds.append({"kind": "cross_stack", "ref": ", ".join(card["highlights"]["cross_stack"])})
    if card["highlights"]["large_changes"]:
        seeds.append({"kind": "large_change", "ref": card["highlights"]["large_changes"][0]})
    if not seeds:
        seeds.append({"kind": "check_in", "ref": None})
    return seeds[:5]


def _status(card: dict[str, Any]) -> str:
    out = card["throughput"]["merged"] or card["throughput"]["items_done"]
    if card["concern_count"]:
        return "concern" if out else "concern_no_output"
    return "clean" if out else "quiet"


def build(ctx: Ctx, member: str) -> dict[str, Any]:
    if member == "all":
        cards = []
        for m in ctx.members:
            c = _member(ctx, m, full=False)
            c["status"] = _status(c)
            cards.append(c)
        return envelope(ctx, "one-on-one", {"sweep": cards}, member="all")
    resolved = ctx.identity.lookup(member)
    if resolved is None or resolved not in ctx.members:
        raise ValueError(f"{member!r} is not an active team member (members: {', '.join(ctx.members)})")
    return envelope(ctx, "one-on-one", {"card": _member(ctx, resolved)}, member=resolved,
                    display=ctx.identity.person(resolved).display, role=ctx.identity.person(resolved).role)
