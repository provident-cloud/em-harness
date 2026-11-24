"""Build, query and describe the search index.

The index is incremental. A manifest beside the vectors records each passage's
digest, so a run embeds only new or changed passages and deletes passages whose
source is gone. Deletion only happens for kinds that loaded completely in that
run and never under `since`, so a locked store or a partial scan cannot wipe
entries it did not see.

Private 1:1 passages are indexed only with `include_private`, are tagged
`private`, and a query returns them only when it also asks for them.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from ..home import Home
from . import backends, loaders
from .documents import Doc

MANIFEST = "manifest.json"
MANIFEST_VERSION = 1


class SearchError(RuntimeError):
    pass


class IndexMismatch(SearchError):
    pass


@dataclass
class IndexReport:
    added: int = 0
    updated: int = 0
    removed: int = 0
    unchanged: int = 0
    total: int = 0
    by_kind: dict[str, int] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    store: str = ""
    embedder: str = ""
    include_private: bool = False
    rebuilt: bool = False


def index_dir(home: Home) -> Path:
    return home.data / "search-index"


def _load_manifest(root: Path) -> dict[str, Any]:
    path = root / MANIFEST
    if not path.exists():
        return {"meta": {}, "docs": {}}
    return json.loads(path.read_text())


def _save_manifest(root: Path, manifest: dict[str, Any]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / (MANIFEST + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=1, sort_keys=True))
    os.replace(tmp, root / MANIFEST)


def _prepare_dir(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o700)  # it holds copies of personal notes


def _wanted_kinds(kinds: Iterable[str] | None, include_private: bool) -> list[str]:
    chosen = list(kinds) if kinds else list(loaders.PUBLIC_KINDS)
    unknown = [k for k in chosen if k not in loaders.KINDS]
    if unknown:
        raise SearchError(f"unknown kind(s) {', '.join(unknown)}; choose from {', '.join(loaders.KINDS)}")
    if include_private:
        chosen += [k for k in loaders.PRIVATE_KINDS if k not in chosen]
    elif any(k in loaders.PRIVATE_KINDS for k in chosen):
        raise SearchError("1:1 notes are private; pass --include-private to index or search them")
    return chosen


def collect(home: Home, cfg: Any, kinds: list[str]) -> tuple[list[Doc], dict[str, str], set[str]]:
    """(documents, {kind: why skipped}, kinds loaded completely)."""
    from ..storage import db

    docs: list[Doc] = []
    skipped: dict[str, str] = {}
    complete: set[str] = set()
    conn = None
    if any(k in loaders.STORE_KINDS for k in kinds) and home.db_path.exists():
        try:
            conn = db.connect(home.db_path, read_only=True)
        except Exception as e:  # locked or unreadable: skip the store kinds, keep the rest
            for k in kinds:
                if k in loaders.STORE_KINDS:
                    skipped[k] = f"store unavailable: {e}"
    try:
        for kind in kinds:
            if kind in skipped:
                continue
            try:
                found = list(loaders.LOADERS[kind](home, conn=conn, size=cfg.chunk_chars, overlap=cfg.chunk_overlap))
            except Exception as e:
                skipped[kind] = f"{type(e).__name__}: {e}"
                continue
            docs.extend(found)
            complete.add(kind)
    finally:
        if conn is not None:
            conn.close()
    return docs, skipped, complete


def index(home: Home, cfg: Any, *, rebuild: bool = False, since: datetime | None = None,
          include_private: bool = False, kinds: Iterable[str] | None = None,
          embedder: backends.Embedder | None = None, now: datetime | None = None) -> IndexReport:
    wanted = _wanted_kinds(kinds, include_private)
    root = index_dir(home)
    embedder = embedder or backends.make_embedder(cfg)
    store_kind = backends.store_kind(cfg.store)
    manifest = _load_manifest(root)
    meta = manifest["meta"]
    if not rebuild:
        if meta.get("embedder") and meta["embedder"] != embedder.name:
            raise IndexMismatch(f"the index was built with {meta['embedder']} and the config now asks for "
                                f"{embedder.name}; vectors are not comparable, run `emh search index --rebuild`")
        if meta.get("store") and meta["store"] != store_kind:
            raise IndexMismatch(f"the index uses the {meta['store']} store and the config now resolves to "
                                f"{store_kind}; run `emh search index --rebuild`")
    _prepare_dir(root)
    store = backends.open_store(store_kind, root)
    report = IndexReport(store=store_kind, embedder=embedder.name, include_private=include_private, rebuilt=rebuild)
    if rebuild:
        store.reset()
        manifest = {"meta": {}, "docs": {}}
        meta = manifest["meta"]

    docs, report.skipped, complete = collect(home, cfg, wanted)
    if since is not None:
        cutoff = since.date()
        docs = [d for d in docs if d.date is None or d.date >= cutoff]
    current: dict[str, Doc] = {d.id: d for d in docs}
    known: dict[str, dict[str, Any]] = manifest["docs"]

    todo = [d for d in current.values() if known.get(d.id, {}).get("digest") != d.digest]
    for start in range(0, len(todo), cfg.batch_size):
        batch = todo[start:start + cfg.batch_size]
        vectors = embedder.embed([d.text for d in batch])
        store.upsert([d.id for d in batch], vectors, [d.text for d in batch], [d.metadata() for d in batch])
        for d in batch:
            if d.id in known:
                report.updated += 1
            else:
                report.added += 1
            known[d.id] = {"digest": d.digest, "kind": d.kind, "private": d.private,
                           "date": d.date.isoformat() if d.date else None}
        _save_manifest(root, manifest)  # progress survives an interrupted run
    report.unchanged = len(current) - len(todo)

    if since is None:
        gone = [i for i, rec in known.items() if rec["kind"] in complete and i not in current]
        store.delete(gone)
        for i in gone:
            known.pop(i)
        report.removed = len(gone)

    meta.update({"version": MANIFEST_VERSION, "embedder": embedder.name, "store": store_kind,
                 "last_index": (now or datetime.now(timezone.utc)).isoformat(),
                 "has_private": bool(meta.get("has_private")) or any(r["private"] for r in known.values())})
    _save_manifest(root, manifest)
    report.total = len(known)
    for rec in known.values():
        report.by_kind[rec["kind"]] = report.by_kind.get(rec["kind"], 0) + 1
    return report


def query(home: Home, cfg: Any, text: str, *, k: int = 5, kinds: Iterable[str] | None = None,
          include_private: bool = False, embedder: backends.Embedder | None = None) -> list[dict[str, Any]]:
    if not text.strip():
        raise SearchError("a query needs text")
    root = index_dir(home)
    meta = _load_manifest(root)["meta"]
    if not meta:
        raise SearchError("no search index yet; run `emh search index`")
    embedder = embedder or backends.make_embedder(cfg)
    if meta.get("embedder") != embedder.name:
        raise IndexMismatch(f"the index was built with {meta.get('embedder')} and the config asks for "
                            f"{embedder.name}; run `emh search index --rebuild`")
    where: dict[str, Any] = {}
    if kinds:
        chosen = list(kinds)
        _wanted_kinds(chosen, include_private)
        where["kind"] = chosen[0] if len(chosen) == 1 else chosen
    if not include_private:
        where["private"] = False
    store = backends.open_store(meta["store"], root)
    hits = store.query(embedder.embed([text])[0], k, where)
    return [{"score": round(h.score, 4), "kind": h.metadata.get("kind"), "title": h.metadata.get("title"),
             "date": h.metadata.get("date") or None, "ref": h.metadata.get("ref"),
             "private": bool(h.metadata.get("private")), "id": h.id, "text": h.text} for h in hits]


def status(home: Home, cfg: Any) -> dict[str, Any]:
    root = index_dir(home)
    manifest = _load_manifest(root)
    meta = manifest["meta"]
    by_kind: dict[str, int] = {}
    for rec in manifest["docs"].values():
        by_kind[rec["kind"]] = by_kind.get(rec["kind"], 0) + 1
    configured_store = backends.store_kind(cfg.store)
    out: dict[str, Any] = {
        "path": str(root), "exists": bool(meta), "passages": len(manifest["docs"]), "by_kind": by_kind,
        "embedder": meta.get("embedder"), "store": meta.get("store"), "last_index": meta.get("last_index"),
        "has_private": bool(meta.get("has_private")),
        "configured": {"embedder": f"{cfg.embedder}:{cfg.model}", "url": cfg.url, "store": configured_store,
                       "chroma_installed": backends.chroma_available()},
    }
    problems = []
    if meta and meta.get("embedder") != out["configured"]["embedder"]:
        problems.append("configured embedder differs from the index; rebuild")
    if meta and meta.get("store") != configured_store:
        problems.append("configured store differs from the index; rebuild")
    out["problems"] = problems
    return out


def report_dict(r: IndexReport) -> dict[str, Any]:
    return asdict(r)

