"""Render a context document as compact Markdown for humans and small models.

The JSON form is the contract; this view is generated from it mechanically:
headings for sections, tables for lists of records, bullets for lists of
values, and an explicit line for every unavailable section.
"""
from __future__ import annotations

from typing import Any

from .base import plain

META = ("skill", "version", "as_of", "today")
MAX_COLS = 8
MAX_CELL = 60


def _cell(v: Any) -> str:
    if v is None:
        return "—"
    if isinstance(v, (list, tuple)):
        text = ", ".join(_cell(x) for x in v)
    elif isinstance(v, dict):
        text = "; ".join(f"{k}={_cell(x)}" for k, x in v.items() if x not in (None, [], {}))
    else:
        text = str(v)
    text = text.replace("|", "/").replace("\n", " ")
    return text if len(text) <= MAX_CELL else text[: MAX_CELL - 1] + "…"


def _table(rows: list[dict[str, Any]]) -> list[str]:
    cols: list[str] = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    cols = cols[:MAX_COLS]
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    out += ["| " + " | ".join(_cell(r.get(c)) for c in cols) + " |" for r in rows]
    return out


def _block(key: str, value: Any, level: int) -> list[str]:
    head = "#" * min(level, 6) + " " + key.replace("_", " ")
    if isinstance(value, dict):
        if value.get("available") is False:
            return [head, f"_unavailable: {value.get('reason')}_", ""]
        scalars = {k: v for k, v in value.items() if not isinstance(v, (dict, list)) and k != "available"}
        nested = {k: v for k, v in value.items() if isinstance(v, (dict, list))}
        out = [head]
        out += [f"- {k.replace('_', ' ')}: {_cell(v)}" for k, v in scalars.items()]
        if scalars:
            out.append("")
        for k, v in nested.items():
            out += _block(k, v, level + 1)
        return out
    if isinstance(value, list):
        if not value:
            return [head, "_none_", ""]
        if all(isinstance(v, dict) for v in value):
            return [head, *_table(value), ""]
        return [head, *[f"- {_cell(v)}" for v in value], ""]
    return [head, _cell(value), ""]


def _principles(rules: list[dict[str, Any]]) -> list[str]:
    """Principles in full: a rule is read as written, never cut to a table cell."""
    out = ["## principles"]
    for r in rules:
        out.append(f"- **{r['title']}** ({r['id']}): {' '.join(str(r['rule']).split())}")
        if r.get("why"):
            out.append(f"  - why: {' '.join(str(r['why']).split())}")
    return [*out, ""]


def markdown(doc: dict[str, Any]) -> str:
    d = plain(doc)
    lines = [f"# {d['skill']} context", f"as of {d['as_of']} (local date {d['today']})", ""]
    for k, v in d.items():
        if k in META:
            continue
        lines += _principles(v) if k == "principles" else _block(k, v, 2)
    return "\n".join(lines).rstrip() + "\n"
