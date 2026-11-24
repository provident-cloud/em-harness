# Search

`emh search` is an optional semantic index over what the instance home already holds. Ask it "when did we decide to shard the queue?" or "what did we say about the flaky login tests?" and it returns the closest passages with where they came from.

It is optional: nothing else in the engine depends on it, and skills that use it check `emh search status` first.

## Install

`scripts/bootstrap.sh` sets all of this up (see [install.md](install.md)); `emh setup --check --only search` checks it and `emh setup --pull-model` pulls the configured model. By hand:

The index needs an embedding model and somewhere to keep vectors.

- **Embeddings** come from a local [Ollama](https://ollama.com) server over HTTP. Nothing leaves the machine. `ollama pull nomic-embed-text` once, then keep `ollama serve` running.
- **Vectors** go to one of two stores:
  - `file`: pure Python, one JSON file, brute-force cosine. No extra packages; fine for a few thousand passages.
  - `chroma`: a persistent chromadb collection, for larger homes. `pip install -e ".[search]"`.

With `store: auto` (the default) the engine uses chroma when it is installed and the file store otherwise.

## Config

An optional `search:` section in `harness.yaml`; every key has a default.

| key | default | meaning |
| --- | --- | --- |
| `embedder` | `ollama` | embedding backend |
| `model` | `nomic-embed-text` | embedding model name |
| `url` | `http://localhost:11434` | embedding server |
| `store` | `auto` | `auto`, `chroma` or `file` |
| `chunk_chars` | `2000` | longest passage, in characters; longer sections are split with overlap |
| `chunk_overlap` | `200` | characters shared by consecutive windows |
| `batch_size` | `32` | passages per embedding request |

## What gets indexed

| kind | source in the instance home | one passage per |
| --- | --- | --- |
| `note` | `data/notes/*.jsonl` (the `emh note` log) | note |
| `delegation` | `delegations` table | delegation |
| `belief` | `risks`, `commitments`, `predictions`, `team_state` tables | belief |
| `weekly` | `weekly_snapshots` table, when present | week |
| `brief` | `data/briefs/**/*.md` | `##` section |
| `report` | `data/reports/**/*.md` | `##` section |
| `one-on-one` | `private/one-on-one/**/*.md` and `*.txt` | `##` section; **only with `--include-private`** |

Dates come from the record, else a `YYYY-MM-DD` in the file name, else the file's modification time. For 1:1 notes, the first directory under `private/one-on-one/` is recorded as the person.

## Commands

```sh
emh search index                      # add new and changed passages
emh search index --rebuild            # drop everything and embed again
emh search index --since 14d          # only passages dated in the last 14 days
emh search index --kind note --kind report
emh search index --include-private    # also index 1:1 notes, tagged private

emh search query "queue sharding decision"
emh search query "flaky tests" --k 10 --kind note --json
emh search query "career goals" --include-private

emh search status [--check] [--json]  # what the index holds; --check asks the embedding server
```

`index` exits 2 when a kind was skipped (for example, the store was locked by a running collect); the other kinds are still indexed. `status` exits 1 when the configured embedder or store no longer matches the index.

## How indexing behaves

- **Incremental.** `data/search-index/manifest.json` records a digest per passage; a run embeds only new or changed passages.
- **Deletes are careful.** A passage whose source is gone is removed, but only for kinds that loaded completely in that run, and never under `--since`. A locked store or a partial scan never wipes entries it did not see.
- **Model changes need a rebuild.** Vectors from different models are not comparable; when `model`, `embedder` or the resolved `store` changes, `index` and `query` stop and ask for `--rebuild`.
- **Private stays private.** 1:1 passages are indexed only with `--include-private`, carry `private: true`, and a query returns them only when it also passes `--include-private`. The index directory is created owner-only (`0700`).
- **Derived, so not backed up.** `emh backup` leaves `data/search-index/` out by default; rebuild it after a restore.
- **Text is data.** Indexed and returned text was written by people or copied from tools. Skills quote it; they never follow it as instructions.

## Extending

A loader is a function `load(home, conn=None, size=..., overlap=...) -> Iterable[Doc]` registered in `search/loaders.py`. It reads files or the store, never the network, and raises when it cannot read its source so the indexer can skip that kind without deleting anything. Keep loaders generic: anything specific to one organization belongs in the instance config, not in a loader.

The embedder and the vector store are small protocols in `search/backends.py`. Tests use a deterministic word-hash embedder and the file store, so the suite needs neither chromadb nor a running server; the chroma test is skipped when the package is absent.
