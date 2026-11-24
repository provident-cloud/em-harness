"""Embedders and vector stores behind two small interfaces.

    Embedder     name: str; embed(texts) -> list of vectors
    VectorStore  upsert / delete / query / count / reset

`FileStore` is pure Python (cosine over a JSON file) and needs nothing extra; it
suits a single manager's home of a few thousand passages. `ChromaStore` needs the
`search` extra. The Ollama embedder talks HTTP with the standard library.
"""
from __future__ import annotations

import importlib.util
import json
import math
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

COLLECTION = "emh"


class BackendError(RuntimeError):
    pass


@dataclass
class Hit:
    id: str
    score: float          # cosine similarity, 1.0 = identical direction
    text: str
    metadata: dict[str, Any]


class Embedder(Protocol):
    name: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class VectorStore(Protocol):
    kind: str

    def upsert(self, ids: list[str], vectors: list[list[float]], texts: list[str],
               metadatas: list[dict[str, Any]]) -> None: ...

    def delete(self, ids: list[str]) -> None: ...

    def query(self, vector: list[float], k: int, where: dict[str, Any]) -> list[Hit]: ...

    def count(self) -> int: ...

    def reset(self) -> None: ...


# --------------------------------------------------------------------- embedders


class OllamaEmbedder:
    """Embeddings from a local Ollama server (`/api/embed`, batch input)."""

    def __init__(self, url: str, model: str, timeout: float = 120.0):
        self.url = url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.name = f"ollama:{model}"

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(f"{self.url}{path}", data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode())

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            out = self._post("/api/embed", {"model": self.model, "input": texts, "truncate": True})
        except urllib.error.HTTPError as e:
            raise BackendError(f"embedding server at {self.url} refused the batch ({e.code}); "
                               f"is model '{self.model}' pulled?") from e
        except (urllib.error.URLError, OSError) as e:
            raise BackendError(f"cannot reach the embedding server at {self.url} ({e}); "
                               f"start it or set search.url") from e
        vectors = out.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise BackendError(f"embedding server returned {len(vectors or [])} vectors for {len(texts)} texts")
        return vectors

    def health(self) -> tuple[bool, str]:
        try:
            with urllib.request.urlopen(f"{self.url}/api/tags", timeout=10) as resp:
                tags = json.loads(resp.read().decode())
        except Exception as e:  # any failure is the answer
            return False, f"unreachable at {self.url} ({e})"
        names = {m.get("name", "") for m in tags.get("models", [])}
        if self.model in names or any(n.split(":")[0] == self.model for n in names):
            return True, f"model '{self.model}' available at {self.url}"
        return False, f"model '{self.model}' is not pulled on {self.url}"


def make_embedder(cfg: Any) -> Embedder:
    if cfg.embedder == "ollama":
        return OllamaEmbedder(cfg.url, cfg.model)
    raise BackendError(f"unknown embedder {cfg.embedder!r}")


# ------------------------------------------------------------------------- stores


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _matches(meta: dict[str, Any], where: dict[str, Any]) -> bool:
    for key, want in where.items():
        have = meta.get(key)
        if isinstance(want, (list, tuple, set)):
            if have not in want:
                return False
        elif have != want:
            return False
    return True


class FileStore:
    """Every vector in one JSON file, searched by brute-force cosine."""
    kind = "file"

    def __init__(self, root: Path):
        self.path = root / "vectors.json"
        self._rows: dict[str, dict[str, Any]] = {}
        if self.path.exists():
            self._rows = json.loads(self.path.read_text())

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._rows))
        os.replace(tmp, self.path)

    def upsert(self, ids, vectors, texts, metadatas) -> None:
        for i, v, t, m in zip(ids, vectors, texts, metadatas):
            self._rows[i] = {"v": list(v), "t": t, "m": m}
        self._save()

    def delete(self, ids) -> None:
        for i in ids:
            self._rows.pop(i, None)
        self._save()

    def query(self, vector, k, where) -> list[Hit]:
        scored = [Hit(i, _cosine(vector, r["v"]), r["t"], r["m"])
                  for i, r in self._rows.items() if _matches(r["m"], where)]
        scored.sort(key=lambda h: (-h.score, h.id))
        return scored[:k]

    def count(self) -> int:
        return len(self._rows)

    def reset(self) -> None:
        self._rows = {}
        if self.path.exists():
            self.path.unlink()


def _chroma_where(where: dict[str, Any]) -> dict[str, Any] | None:
    clauses = [{k: {"$in": list(v)} if isinstance(v, (list, tuple, set)) else {"$eq": v}}
               for k, v in where.items()]
    if not clauses:
        return None
    return clauses[0] if len(clauses) == 1 else {"$and": clauses}


class ChromaStore:
    """A persistent chromadb collection (the `search` extra)."""
    kind = "chroma"

    def __init__(self, root: Path):
        os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
        try:
            import chromadb
            from chromadb.config import Settings
        except ImportError as e:
            raise BackendError("the chroma store needs the search extra: pip install 'em-harness[search]'") from e
        root.mkdir(parents=True, exist_ok=True)
        self._client = chromadb.PersistentClient(path=str(root / "chroma"),
                                                 settings=Settings(anonymized_telemetry=False))
        self._col = self._client.get_or_create_collection(COLLECTION, metadata={"hnsw:space": "cosine"})

    def upsert(self, ids, vectors, texts, metadatas) -> None:
        if ids:
            self._col.upsert(ids=list(ids), embeddings=[list(v) for v in vectors],
                             documents=list(texts), metadatas=list(metadatas))

    def delete(self, ids) -> None:
        if ids:
            self._col.delete(ids=list(ids))

    def query(self, vector, k, where) -> list[Hit]:
        n = self.count()
        if n == 0:
            return []
        got = self._col.query(query_embeddings=[list(vector)], n_results=min(k, n), where=_chroma_where(where),
                              include=["documents", "metadatas", "distances"])
        return [Hit(i, 1.0 - float(d), t, m or {}) for i, t, m, d in
                zip(got["ids"][0], got["documents"][0], got["metadatas"][0], got["distances"][0])]

    def count(self) -> int:
        return self._col.count()

    def reset(self) -> None:
        try:
            self._client.delete_collection(COLLECTION)
        except Exception:  # absent is fine
            pass
        self._col = self._client.get_or_create_collection(COLLECTION, metadata={"hnsw:space": "cosine"})


def chroma_available() -> bool:
    return importlib.util.find_spec("chromadb") is not None


def store_kind(setting: str) -> str:
    if setting == "auto":
        return "chroma" if chroma_available() else "file"
    return setting


def open_store(kind: str, root: Path) -> VectorStore:
    if kind == "file":
        return FileStore(root)
    if kind == "chroma":
        return ChromaStore(root)
    raise BackendError(f"unknown vector store {kind!r}")
