"""The unit of indexing and the text-splitting helpers loaders share."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

_H2 = re.compile(r"(?m)^(##\s+.*)$")
_DATE_IN_NAME = re.compile(r"(\d{4}-\d{2}-\d{2})")


@dataclass
class Doc:
    """One searchable passage.

    key     stable identity of the passage within the home (`note:n-ab12`,
            `report:weekly/2026-03-02.md#2`); re-indexing unchanged input is a no-op
    kind    note | delegation | belief | weekly | brief | report | one-on-one
    ref     where a reader finds the original (a file and line, or table:id)
    private True only for 1:1 material; never returned unless asked for
    """
    key: str
    kind: str
    text: str
    ref: str
    title: str = ""
    date: date | None = None
    private: bool = False
    facets: dict[str, str] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return hashlib.sha1(self.key.encode()).hexdigest()[:20]

    @property
    def digest(self) -> str:
        return hashlib.sha1(f"{self.kind}\x00{self.title}\x00{self.text}".encode()).hexdigest()

    def metadata(self) -> dict[str, Any]:
        """Scalar-only metadata, as vector stores require."""
        meta: dict[str, Any] = {
            "kind": self.kind, "ref": self.ref, "title": self.title,
            "date": self.date.isoformat() if self.date else "", "private": self.private,
        }
        for k, v in self.facets.items():
            if v not in (None, ""):
                meta[f"f_{k}"] = str(v)
        return meta


def sections(text: str) -> list[tuple[str, str]]:
    """Split markdown on level-2 headings into (heading, body) pairs. Text before
    the first heading comes back under the heading ''."""
    parts = _H2.split(text)
    out: list[tuple[str, str]] = []
    head = parts[0].strip()
    if head:
        out.append(("", head))
    for i in range(1, len(parts), 2):
        heading = parts[i].lstrip("#").strip()
        body = (parts[i + 1] if i + 1 < len(parts) else "").strip()
        out.append((heading, f"{parts[i].strip()}\n{body}".strip()))
    return out


def windows(text: str, size: int, overlap: int) -> list[str]:
    """Cut text longer than `size` characters into overlapping windows."""
    text = text.strip()
    if len(text) <= size:
        return [text] if text else []
    step = max(1, size - overlap)
    return [text[i:i + size] for i in range(0, len(text) - overlap, step)]


def date_from_name(name: str) -> date | None:
    m = _DATE_IN_NAME.search(name)
    if not m:
        return None
    try:
        return date.fromisoformat(m.group(1))
    except ValueError:
        return None


def flatten(record: dict[str, Any], keys: tuple[str, ...] | None = None) -> str:
    """`key: value` lines for the non-empty fields of a record, in `keys` order."""
    lines = []
    for k in keys or tuple(record):
        v = record.get(k)
        if v is None or v == "" or v == []:
            continue
        if isinstance(v, (list, tuple)):
            v = ", ".join(str(x) for x in v)
        lines.append(f"{k}: {v}")
    return "\n".join(lines)
