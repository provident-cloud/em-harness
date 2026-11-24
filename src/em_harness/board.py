"""The project board: every open project's owner, status, progress, original
versus current target, slip, next milestone and open items, from the store.

Read-only and offline; refresh the store with `emh collect tracker` first.
"""
from __future__ import annotations

from statistics import mean, median
from typing import Any

from .storage import queries

GROUP_BY = ("group", "owner", "rag", "none")
_KEY = {"group": "group_name", "owner": "owner", "rag": "rag"}


def build(conn: Any, *, group: str | None = None, include_closed: bool = False) -> dict[str, Any]:
    rows = queries.run(conn, "project_board", include_closed=include_closed)
    if group is not None:
        rows = [r for r in rows if (r["group_name"] or "").casefold() == group.casefold()]
    nxt = {(m["source"], m["project_source_id"]): m for m in queries.run(conn, "project_next_milestones")}
    for r in rows:
        r["pct"] = None if r["progress"] is None else round(r["progress"] * 100)
        m = nxt.get((r["source"], r["source_id"]))
        r["next_milestone"] = None if m is None else {
            "name": m["name"], "target_date": m["target_date"], "open_items": m["issues_open"]}
    acc = queries.run(conn, "project_estimate_accuracy")
    days = [a["accuracy_days"] for a in acc]
    baseline = {
        "projects": len(days),
        "median_days_late": median(days) if days else None,
        "mean_days_late": round(mean(days), 1) if days else None,
        "on_time_or_early": sum(d <= 0 for d in days),
        "late": sum(d > 0 for d in days),
    }
    return {"projects": rows, "accuracy": acc, "baseline": baseline}


def sections(rows: list[dict[str, Any]], by: str) -> list[tuple[str, list[dict[str, Any]]]]:
    if by == "none":
        return [("", rows)]
    out: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        out.setdefault(r.get(_KEY[by]) or "(none)", []).append(r)
    return list(out.items())


COLUMNS = ("rag", "project", "owner", "secondary", "status", "pct", "original", "target", "slip", "moves",
           "next milestone", "open")


def cells(r: dict[str, Any]) -> tuple[str, ...]:
    def d(v: Any) -> str:
        return "-" if v is None else str(v)

    m = r["next_milestone"]
    nm = "-" if m is None else f"{m['name']} ({d(m['target_date'])})"
    slip = r["slip_days"]
    return (d(r["rag"]).upper(), r["name"], d(r["owner"]), d(r["secondary"]), d(r["status"]),
            "-" if r["pct"] is None else f"{r['pct']}%", d(r["first_target_date"]), d(r["target_date"]),
            "-" if slip is None else (f"+{slip}d" if slip > 0 else f"{slip}d"), d(r["target_date_moves"]),
            nm, d(r["open_items"]))


def markdown(board: dict[str, Any], by: str, accuracy: bool) -> str:
    lines: list[str] = []
    for title, rows in sections(board["projects"], by):
        if title:
            lines += [f"### {title}", ""]
        lines.append("| " + " | ".join(COLUMNS) + " |")
        lines.append("|" + "---|" * len(COLUMNS))
        for r in rows:
            lines.append("| " + " | ".join(c.replace("|", "\\|") for c in cells(r)) + " |")
        lines.append("")
    if accuracy:
        b = board["baseline"]
        lines += ["### Estimate accuracy", "",
                  f"{b['projects']} completed project(s); median {b['median_days_late']} day(s) late, "
                  f"{b['on_time_or_early']} on time or early, {b['late']} late.", ""]
    return "\n".join(lines).rstrip() + "\n"
