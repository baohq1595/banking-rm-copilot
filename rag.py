"""Tiny RAG index over the bank's policy documents.

Three steps, all visible:
  1. chunk  - split each markdown file at its "##" headings, and prefix every
              chunk with its document title so it still makes sense alone;
  2. embed  - turn each chunk into a 768-number vector with gemini-embedding-001
              (cached on disk, keyed by the chunk text, so restarts are free);
  3. search - embed the question the same way and rank chunks by cosine
              similarity (how much two vectors point the same way).

Deliberately no vector database: numpy over ~20 chunks is the whole trick.
"""
from __future__ import annotations

import hashlib
import json
import re

import numpy as np

from config import DATA, RUNTIME, embed

CACHE = RUNTIME / "embedding_cache.json"


def chunk_docs() -> list[dict]:
    chunks = []
    for path in sorted((DATA / "docs").glob("*.md")):
        text = path.read_text()
        doc_title = ""
        current_title, current_lines = None, []

        def flush():
            body = "\n".join(current_lines).strip()
            if current_title and body:
                chunks.append({
                    "id": f"{path.stem}#{len(chunks)}",
                    "source": path.name, "section": current_title,
                    "text": f"[{doc_title} / {current_title}]\n{body}",
                })

        for line in text.splitlines():
            if line.startswith("# "):
                flush()
                doc_title = line[2:].strip()
                current_title, current_lines = None, []
            elif line.startswith("## "):
                flush()
                current_title, current_lines = line[3:].strip(), []
            else:
                current_lines.append(line)
        flush()
    return chunks


class PolicyIndex:
    def __init__(self):
        self.chunks = chunk_docs()
        cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
        keys = [hashlib.sha1(c["text"].encode()).hexdigest() for c in self.chunks]
        missing = [i for i, k in enumerate(keys) if k not in cache]
        if missing:
            vecs = embed([self.chunks[i]["text"] for i in missing])
            for i, v in zip(missing, vecs):
                cache[keys[i]] = v
            CACHE.write_text(json.dumps(cache))
        m = np.array([cache[k] for k in keys], dtype=np.float32)
        self.matrix = m / np.linalg.norm(m, axis=1, keepdims=True)

    def search(self, query: str, k: int = 4) -> list[dict]:
        q = np.array(embed([query], task="RETRIEVAL_QUERY")[0], dtype=np.float32)
        q /= np.linalg.norm(q)
        scores = self.matrix @ q
        top = np.argsort(-scores)[:k]
        return [{**self.chunks[i], "score": round(float(scores[i]), 3)} for i in top]


_index: PolicyIndex | None = None


def index() -> PolicyIndex:
    global _index
    if _index is None:
        _index = PolicyIndex()
    return _index


if __name__ == "__main__":
    for c in chunk_docs():
        print(c["id"], "|", c["section"], "|", len(c["text"]), "chars")
    for hit in index().search("concentration limit for a conservative client"):
        print(hit["score"], hit["source"], hit["section"])
