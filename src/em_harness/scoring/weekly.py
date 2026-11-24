"""Weekly report arithmetic: work categories, week-over-week change, roster order.

Work categories follow conventional-commit types. An item gets exactly one:

    1. a conventional-commit prefix in its title (`feat:`, `fix(api):`, `perf!:` ...);
       docs, style, ci and build count as chore
    2. a label listed in scoring.weekly.category_labels, then the semantic labels
       (labels.bug -> fix, labels.feature -> feat, labels.tech_debt -> refactor)
    3. keywords in the title
    4. otherwise chore

customer_facing = feat + fix + perf; overhead = chore + refactor + test, both as
whole percentages of the categorized total.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

CATEGORIES = ("feat", "fix", "perf", "refactor", "test", "chore")
CUSTOMER_FACING = ("feat", "fix", "perf")
OVERHEAD = ("chore", "refactor", "test")
_PREFIX = re.compile(r"^\s*(feat|fix|perf|refactor|test|chore|docs|style|ci|build)(\([^)]*\))?!?:", re.I)
_MINOR = {"docs", "style", "ci", "build"}
_SEMANTIC = {"bug": "fix", "feature": "feat", "tech_debt": "refactor"}
_KEYWORDS = (
    ("fix", r"\b(fix|fixes|fixed|bug|broken|regression|hotfix|crash|error)\b"),
    ("perf", r"\b(perf|performance|latency|faster|slow|speed ?up|optimi[sz]e)\b"),
    ("test", r"\b(tests?|coverage|flaky)\b"),
    ("refactor", r"\b(refactor|clean ?up|simplify|rename|deprecate|remove)\b"),
    ("feat", r"\b(add|adds|added|support|new|introduce|enable|allow|launch)\b"),
)
BLOCK = "\u2588"
LOWER_IS_BETTER = ("pages_total", "pages_genuine", "pages_escalated", "monitors_firing", "monitors_muted",
                   "open_prs_changes_requested", "stale_wip_count", "cycle_time_median_days")


def categorize(title: str | None, labels: Iterable[str] = (), *, category_labels: dict[str, str] | None = None,
               semantic_labels: dict[str, str] | None = None) -> tuple[str, str]:
    """(category, basis) where basis is prefix | label | keyword | default."""
    title = title or ""
    m = _PREFIX.match(title)
    if m:
        kind = m.group(1).lower()
        return ("chore" if kind in _MINOR else kind), "prefix"
    labels = list(labels or [])
    for label in labels:
        cat = (category_labels or {}).get(label)
        if cat in CATEGORIES:
            return cat, "label"
    for role, cat in _SEMANTIC.items():
        name = (semantic_labels or {}).get(role)
        if name and name in labels:
            return cat, "label"
    for cat, pattern in _KEYWORDS:
        if re.search(pattern, title, re.I):
            return cat, "keyword"
    return "chore", "default"


def breakdown(categories: Iterable[str]) -> dict[str, Any]:
    counts = {c: 0 for c in CATEGORIES}
    for c in categories:
        counts[c] += 1
    total = sum(counts.values())
    pct = lambda keys: round(100 * sum(counts[k] for k in keys) / total) if total else None  # noqa: E731
    return {"counts": counts, "total": total, "customer_facing_pct": pct(CUSTOMER_FACING),
            "overhead_pct": pct(OVERHEAD)}


def bar_chart(counts: dict[str, int], width: int = 20) -> list[str]:
    """One row per non-zero category, largest first, bar scaled to the largest."""
    total = sum(counts.values())
    if not total:
        return []
    top = max(counts.values())
    rows = sorted(((c, n) for c, n in counts.items() if n), key=lambda r: (-r[1], CATEGORIES.index(r[0])))
    return [f"{c:<9}{BLOCK * max(1, round(n / top * width))} {n} ({round(100 * n / total)}%)" for c, n in rows]


def wow(this: float | None, prev: float | None) -> int | None:
    """Signed whole-percent change, or None when either side is missing, the
    previous value is zero, or nothing changed."""
    if this is None or prev is None or prev == 0 or this == prev:
        return None
    return round((this - prev) / prev * 100)


def compare(this: dict[str, Any], prev: dict[str, Any]) -> list[dict[str, Any]]:
    """Numeric keys present in either week, with change and whether it is good."""
    out = []
    for key in sorted(set(this) | set(prev)):
        a, b = this.get(key), prev.get(key)
        if not all(v is None or (isinstance(v, (int, float)) and not isinstance(v, bool)) for v in (a, b)):
            continue
        change = wow(a, b)
        direction = None
        if a is not None and b is not None and a != b:
            better = (a < b) if key in LOWER_IS_BETTER else (a > b)
            direction = "better" if better else "worse"
        out.append({"key": key, "this_week": a, "prev_week": b, "change_pct": change, "direction": direction})
    return out


def roster_order(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Most shipped first (items + merged changes), then open changes, then id."""
    return sorted(rows, key=lambda r: (-(r["items_done"] + r["changes_merged"]), -r["changes_open"], r["member"]))
