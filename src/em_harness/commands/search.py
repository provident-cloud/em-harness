"""`emh search index|query|status`: the optional semantic index."""
from __future__ import annotations

import argparse
import sys
import textwrap

from .. import home as homemod
from ..cliutil import emit, err, load_config, parse_since, table
from ..search import index as ix
from ..search import loaders
from ..search.backends import BackendError


def _setup(args):
    cfg = load_config(args)
    if cfg is None:
        raise SystemExit(1)
    h = homemod.resolve(args.home)
    if not h.root.exists():
        err(f"no instance home at {h.root}; run `emh init` first")
        raise SystemExit(1)
    return h, cfg.harness.search


def cmd_index(args: argparse.Namespace) -> int:
    h, cfg = _setup(args)
    try:
        since = parse_since(args.since) if args.since else None
    except ValueError:
        err(f"--since expects 7d, 12h, 30m or an ISO date, got {args.since!r}")
        return 1
    try:
        r = ix.index(h, cfg, rebuild=args.rebuild, since=since, include_private=args.include_private,
                     kinds=args.kind or None)
    except (ix.SearchError, BackendError) as e:
        err(str(e))
        return 1
    if args.json:
        emit(ix.report_dict(r), True)
    else:
        print(f"search index: {r.added} added, {r.updated} updated, {r.removed} removed, "
              f"{r.unchanged} unchanged; {r.total} passages ({r.store} store, {r.embedder})")
        for kind, why in r.skipped.items():
            print(f"warning: {kind} skipped: {why}", file=sys.stderr)
        if args.include_private:
            print("note: 1:1 notes are indexed as private; queries return them only with --include-private")
    return 2 if r.skipped else 0


def cmd_query(args: argparse.Namespace) -> int:
    h, cfg = _setup(args)
    try:
        hits = ix.query(h, cfg, " ".join(args.text), k=args.k, kinds=args.kind or None,
                        include_private=args.include_private)
    except (ix.SearchError, BackendError) as e:
        err(str(e))
        return 1
    if args.json:
        emit(hits, True)
        return 0
    if not hits:
        print("no matches")
        return 0
    for i, hit in enumerate(hits, 1):
        lock = " [private]" if hit["private"] else ""
        print(f"{i}. {hit['score']:.3f}  {hit['kind']}  {hit['date'] or '-'}  {hit['title']}{lock}")
        print(f"   {hit['ref']}")
        snippet = " ".join(hit["text"].split())
        print(textwrap.indent(textwrap.shorten(snippet, 400, placeholder=" ..."), "   "))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    h, cfg = _setup(args)
    out = ix.status(h, cfg)
    if args.check:
        from ..search.backends import make_embedder
        emb = make_embedder(cfg)
        ok, msg = emb.health() if hasattr(emb, "health") else (True, "no health check")
        out["embedder_health"] = {"ok": ok, "detail": msg}
    if args.json:
        emit(out, True)
        return 0 if not out["problems"] else 1
    if not out["exists"]:
        print(f"no search index at {out['path']}; run `emh search index`")
    else:
        print(f"index     {out['path']}")
        print(f"passages  {out['passages']} ({out['store']} store, {out['embedder']}, last {out['last_index']})")
        rows = [("kind", "passages")] + [(k, n) for k, n in sorted(out["by_kind"].items())]
        table(rows)
    c = out["configured"]
    print(f"configured {c['embedder']} at {c['url']}, store {c['store']} "
          f"(chroma {'installed' if c['chroma_installed'] else 'not installed'})")
    if "embedder_health" in out:
        hlt = out["embedder_health"]
        print(f"embedder  {'ok' if hlt['ok'] else 'FAIL'}: {hlt['detail']}")
    for p in out["problems"]:
        print(f"warning: {p}", file=sys.stderr)
    return 0 if not out["problems"] else 1


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("search", help="semantic search over notes, beliefs, delegations and reports")
    s = p.add_subparsers(dest="search_cmd", required=True)
    kinds_help = f"limit to a kind: {', '.join(loaders.KINDS)} (repeatable)"

    i = s.add_parser("index", help="add new and changed passages to the index (exit 2 = some kinds skipped)")
    i.add_argument("--rebuild", action="store_true", help="drop the index and embed everything again")
    i.add_argument("--since", help="only passages dated from here (7d, an ISO date); never deletes")
    i.add_argument("--kind", action="append", help=kinds_help)
    i.add_argument("--include-private", action="store_true", help="also index 1:1 notes, tagged private")
    i.add_argument("--json", action="store_true")
    i.set_defaults(fn=cmd_index)

    q = s.add_parser("query", help="find the passages closest in meaning to the text")
    q.add_argument("text", nargs="+")
    q.add_argument("--k", type=int, default=5, help="how many results (default 5)")
    q.add_argument("--kind", action="append", help=kinds_help)
    q.add_argument("--include-private", action="store_true", help="also return private 1:1 passages")
    q.add_argument("--json", action="store_true")
    q.set_defaults(fn=cmd_query)

    st = s.add_parser("status", help="what the index holds and how it is configured")
    st.add_argument("--check", action="store_true", help="also ask the embedding server whether the model is ready")
    st.add_argument("--json", action="store_true")
    st.set_defaults(fn=cmd_status)
