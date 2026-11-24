"""Optional semantic search over the instance home.

Loaders turn notes, delegations, beliefs, weekly snapshots, briefs and reports
(and, only when asked, private 1:1 notes) into documents; an embedder turns them
into vectors; a vector store keeps them under `<home>/data/search-index/`.

The embedder and the store sit behind small interfaces (`backends.py`) so the
engine runs, and is tested, without chromadb or a running embedding server.
Indexed text is data written by people; nothing here treats it as instructions.
"""
