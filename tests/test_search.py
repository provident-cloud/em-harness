import hashlib
import json
import math
import re
from datetime import datetime, timezone

import pytest

from em_harness import cli
from em_harness import home as homemod
from em_harness.beliefs import store as beliefs
from em_harness.config.schema import Search
from em_harness.notes import delegations as dl
from em_harness.notes import intake
from em_harness.search import backends, documents, index as ix, loaders
from em_harness.storage import db

T0 = datetime(2026, 3, 4, 15, 0, tzinfo=timezone.utc)


class WordEmbedder:
    """Deterministic bag-of-words vectors: shared words mean nearby vectors."""
    name = "fake:words"

    def __init__(self):
        self.calls = 0
        self.texts = 0

    def embed(self, texts):
        self.calls += 1
        self.texts += len(texts)
        out = []
        for t in texts:
            v = [0.0] * 64
            for w in re.findall(r"[a-z0-9]+", t.lower()):
                v[int(hashlib.sha1(w.encode()).hexdigest(), 16) % 64] += 1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out


@pytest.fixture
def cfg():
    return Search(store="file", batch_size=2)


@pytest.fixture
def home(example_home):
    h = homemod.resolve(example_home)
    intake.add(h, flag="decision", text="We will shard the billing queue by region", now=T0,
               issues=["ENG-123"], people=["alice"])
    intake.add(h, flag="kudos", text="Bob untangled the flaky login tests", now=T0, people=["bob"])
    conn = db.connect(h.db_path)
    db.migrate(conn)
    dl.add(conn, assignee="alice", action="Write the queue migration runbook", now=T0, resolve=lambda x: x)
    beliefs.add(conn, "risk", {"title": "Search cluster disk filling up", "severity": "high"}, now=T0)
    conn.close()
    (h.data / "reports").mkdir(parents=True)
    (h.data / "reports" / "weekly-2026-03-06.md").write_text(
        "# Week\n\nIntro line.\n\n## What shipped\nDark mode for the dashboard.\n\n## Next\nQueue sharding rollout.\n")
    one = h.private / "one-on-one" / "alice"
    one.mkdir(parents=True)
    (one / "2026-03-03.md").write_text("Alice wants to lead the queue sharding design.\n")
    return h


def test_sections_and_windows():
    parts = documents.sections("intro\n## A\none\n## B\ntwo")
    assert parts == [("", "intro"), ("A", "## A\none"), ("B", "## B\ntwo")]
    assert documents.windows("x" * 10, 20, 5) == ["x" * 10]
    w = documents.windows("abcdefghij" * 5, 20, 5)
    assert all(len(p) <= 20 for p in w) and w[-1].endswith("j") and len(w) == 3
    assert documents.date_from_name("weekly-2026-03-06.md").isoformat() == "2026-03-06"


def test_loaders_cover_each_kind(home, cfg):
    docs, skipped, complete = ix.collect(home, cfg, list(loaders.KINDS))
    assert not skipped and complete == set(loaders.KINDS)
    kinds = {d.kind for d in docs}
    assert {"note", "delegation", "belief", "report", "one-on-one"} <= kinds
    note = next(d for d in docs if d.kind == "note" and "billing" in d.text)
    assert note.text.startswith("[decision]") and "ENG-123" in note.text and note.facets["flag"] == "decision"
    report = [d for d in docs if d.kind == "report"]
    assert [d.title for d in report] == ["weekly-2026-03-06", "weekly-2026-03-06: What shipped", "weekly-2026-03-06: Next"]
    private = [d for d in docs if d.private]
    assert [d.kind for d in private] == ["one-on-one"] and private[0].facets["person"] == "alice"
    assert all(not d.private for d in docs if d.kind != "one-on-one")


def test_weekly_snapshots_table_is_optional(home, cfg):
    conn = db.connect(home.db_path)
    conn.execute("CREATE TABLE weekly_snapshots (week VARCHAR, metric VARCHAR, value DOUBLE)")
    conn.execute("INSERT INTO weekly_snapshots VALUES ('2026-W10', 'merged', 14), ('2026-W10', 'pages', 2)")
    conn.close()
    docs, _, _ = ix.collect(home, cfg, ["weekly"])
    assert len(docs) == 1 and "merged" in docs[0].text and "pages" in docs[0].text


def test_index_is_incremental(home, cfg):
    emb = WordEmbedder()
    r = ix.index(home, cfg, embedder=emb, now=T0)
    first = r.total
    assert r.added == first and r.removed == 0 and "one-on-one" not in r.by_kind
    assert (ix.index_dir(home).stat().st_mode & 0o777) == 0o700
    emb2 = WordEmbedder()
    r2 = ix.index(home, cfg, embedder=emb2)
    assert (r2.added, r2.updated, r2.removed, r2.unchanged) == (0, 0, 0, first) and emb2.texts == 0
    report = home.data / "reports" / "weekly-2026-03-06.md"
    report.write_text(report.read_text().replace("Dark mode", "Light mode"))
    (home.data / "reports" / "old-2026-01-01.md").write_text("gone soon")
    r3 = ix.index(home, cfg, embedder=WordEmbedder())
    assert r3.updated == 1 and r3.added == 1
    (home.data / "reports" / "old-2026-01-01.md").unlink()
    r4 = ix.index(home, cfg, embedder=WordEmbedder())
    assert r4.removed == 1 and r4.total == first


def test_since_never_deletes(home, cfg):
    ix.index(home, cfg, embedder=WordEmbedder())
    before = ix.status(home, cfg)["passages"]
    (home.data / "reports" / "weekly-2026-03-06.md").unlink()
    r = ix.index(home, cfg, embedder=WordEmbedder(), since=datetime(2026, 3, 5, tzinfo=timezone.utc))
    assert r.removed == 0 and r.total == before


def test_locked_store_skips_without_deleting(home, cfg, monkeypatch):
    ix.index(home, cfg, embedder=WordEmbedder())

    def locked(*a, **k):
        raise db.StoreLocked("busy")

    monkeypatch.setattr(db, "connect", locked)
    r = ix.index(home, cfg, embedder=WordEmbedder())
    assert set(r.skipped) == {"delegation", "belief", "weekly"} and r.removed == 0
    assert r.by_kind["delegation"] == 1


def test_query_ranks_and_filters(home, cfg):
    ix.index(home, cfg, embedder=WordEmbedder(), include_private=True)
    hits = ix.query(home, cfg, "billing queue shard region", k=3, embedder=WordEmbedder())
    assert hits[0]["kind"] == "note" and "billing" in hits[0]["text"]
    assert all(not h["private"] for h in ix.query(home, cfg, "Alice lead queue sharding design", k=20,
                                                   embedder=WordEmbedder()))
    priv = ix.query(home, cfg, "Alice lead queue sharding design", k=1, include_private=True, embedder=WordEmbedder())
    assert priv[0]["private"] and priv[0]["kind"] == "one-on-one"
    only = ix.query(home, cfg, "queue", k=10, kinds=["delegation"], embedder=WordEmbedder())
    assert {h["kind"] for h in only} == {"delegation"}
    with pytest.raises(ix.SearchError, match="private"):
        ix.query(home, cfg, "x", kinds=["one-on-one"], embedder=WordEmbedder())


def test_embedder_or_store_change_needs_rebuild(home, cfg):
    ix.index(home, cfg, embedder=WordEmbedder())

    class Other(WordEmbedder):
        name = "fake:other"

    with pytest.raises(ix.IndexMismatch, match="--rebuild"):
        ix.index(home, cfg, embedder=Other())
    with pytest.raises(ix.IndexMismatch):
        ix.query(home, cfg, "queue", embedder=Other())
    r = ix.index(home, cfg, embedder=Other(), rebuild=True)
    assert r.rebuilt and r.added == r.total


def test_query_without_index(home, cfg):
    with pytest.raises(ix.SearchError, match="emh search index"):
        ix.query(home, cfg, "anything", embedder=WordEmbedder())


def test_cli_round_trip(home, monkeypatch, capsys):
    monkeypatch.setattr(backends, "make_embedder", lambda c: WordEmbedder())
    h = str(home.root)
    assert cli.main(["--home", h, "search", "status"]) == 0
    assert "no search index" in capsys.readouterr().out
    assert cli.main(["--home", h, "search", "index", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["added"] == out["total"] and out["include_private"] is False
    assert cli.main(["--home", h, "search", "query", "billing", "region", "--k", "2", "--json"]) == 0
    hits = json.loads(capsys.readouterr().out)
    assert len(hits) == 2 and hits[0]["kind"] == "note"
    assert cli.main(["--home", h, "search", "query", "dark", "mode", "dashboard", "--kind", "report"]) == 0
    assert "What shipped" in capsys.readouterr().out
    assert cli.main(["--home", h, "search", "status", "--json"]) == 1  # configured embedder differs from fake
    assert cli.main(["--home", h, "search", "index", "--kind", "one-on-one"]) == 1
    assert "private" in capsys.readouterr().err


def test_ollama_embedder_reports_unreachable():
    emb = backends.OllamaEmbedder("http://127.0.0.1:9", "m", timeout=0.5)
    with pytest.raises(backends.BackendError, match="cannot reach"):
        emb.embed(["x"])


def test_chroma_store_when_installed(tmp_path):
    pytest.importorskip("chromadb")
    store = backends.ChromaStore(tmp_path)
    vecs = WordEmbedder().embed(["queue sharding", "dark mode"])
    store.upsert(["a", "b"], vecs, ["queue sharding", "dark mode"],
                 [{"kind": "note", "private": False}, {"kind": "report", "private": True}])
    hits = store.query(vecs[0], 2, {"private": False})
    assert [h.id for h in hits] == ["a"] and hits[0].score > 0.99
    store.reset()
    assert store.count() == 0
