"""Map configured source kinds to collector classes.

A collector registers itself with `@register`. It is enabled only when the config
has a `sources.<section>` block whose `kind` matches; an unconfigured source is
never collected and never reported as a failure.
"""
from __future__ import annotations

from typing import Any

from ..config import Config
from ..storage.db import CANONICAL_TABLES
from .base import Collector, CollectorContext

_REGISTRY: dict[tuple[str, str], list[type[Collector]]] = {}


def register(cls: type[Collector]) -> type[Collector]:
    if not (cls.name and cls.section and cls.kind and cls.tables):
        raise TypeError(f"{cls.__name__} must set name, section, kind and tables")
    unknown = set(cls.tables) - set(CANONICAL_TABLES)
    if unknown:
        raise TypeError(f"{cls.__name__} writes non-canonical table(s): {', '.join(sorted(unknown))}")
    for other in all_classes():
        if other.name == cls.name and other is not cls:
            raise TypeError(f"collector name {cls.name!r} already registered by {other.__name__}")
    bucket = _REGISTRY.setdefault((cls.section, cls.kind), [])
    if cls not in bucket:
        bucket.append(cls)
    return cls


def all_classes() -> list[type[Collector]]:
    return [c for group in _REGISTRY.values() for c in group]


def enabled(config: Config) -> list[tuple[type[Collector], Any]]:
    """(collector class, its source settings) for every configured source with a collector."""
    out = []
    for section, settings in config.harness.sources.configured().items():
        for cls in _REGISTRY.get((section, settings.kind), []):
            out.append((cls, settings))
    return out


def unmatched(config: Config) -> list[tuple[str, str]]:
    """Configured (section, kind) pairs that no installed collector serves."""
    return [(s, v.kind) for s, v in config.harness.sources.configured().items()
            if not _REGISTRY.get((s, v.kind))]


def select(ctx: CollectorContext, names: list[str] | None = None) -> list[Collector]:
    """Instantiate enabled collectors. `names` may be collector names, sections or kinds.
    Raises KeyError listing names that match nothing enabled."""
    pairs = enabled(ctx.config)
    if not names:
        return [cls(ctx, s) for cls, s in pairs]
    chosen, missing = [], []
    for n in names:
        hits = [(cls, s) for cls, s in pairs if n in (cls.name, cls.section, cls.kind)]
        if not hits:
            missing.append(n)
        for h in hits:
            if h not in chosen:
                chosen.append(h)
    if missing:
        known = sorted({cls.name for cls, _ in pairs})
        raise KeyError(f"no enabled collector matches {', '.join(missing)} (enabled: {', '.join(known) or 'none'})")
    return [cls(ctx, s) for cls, s in chosen]


def capabilities(config: Config) -> dict[str, list[str]]:
    """Canonical table -> names of enabled collectors that populate it."""
    out: dict[str, list[str]] = {t: [] for t in CANONICAL_TABLES}
    for cls, _ in enabled(config):
        for t in cls.tables:
            out[t].append(cls.name)
    return out
