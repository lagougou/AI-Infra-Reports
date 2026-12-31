"""A dependency-free RAG MVP for the lab gateway.

This is deliberately small: fixed-size chunking, a hashed bag-of-words
embedding (signed feature hashing into a 512-d vector), an in-memory vector
store and cosine retrieval. It is not a semantic embedding model; swap
`embed()` for sentence-transformers + Chroma/FAISS without changing the HTTP
API when this graduates from the lab.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass


_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]")


def _tokens(text: str) -> list[str]:
    lowered = text.lower()
    tokens = _TOKEN_RE.findall(lowered)
    # Chinese bigrams make matching a little more selective than single chars.
    han = [t for t in tokens if len(t) == 1 and "\u4e00" <= t <= "\u9fff"]
    tokens += [han[i] + han[i + 1] for i in range(len(han) - 1)]
    return tokens


def embed(text: str, dim: int = 512) -> list[float]:
    vec = [0.0] * dim
    for token in _tokens(text):
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=9).digest()
        idx = int.from_bytes(digest[:4], "little") % dim
        vec[idx] += 1.0 if digest[4] & 1 else -1.0
    norm = math.sqrt(sum(x * x for x in vec))
    if norm:
        vec = [x / norm for x in vec]
    return vec


def chunk_text(text: str, max_chars: int = 600, overlap: int = 80) -> list[str]:
    text = text.strip()
    if not text:
        return []
    chunks: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        if len(para) <= max_chars:
            chunks.append(para)
            continue
        step = max(1, max_chars - overlap)
        for start in range(0, len(para), step):
            piece = para[start:start + max_chars]
            if piece:
                chunks.append(piece)
            if start + max_chars >= len(para):
                break
    return chunks


@dataclass
class Hit:
    doc_id: str
    title: str
    chunk_id: str
    text: str
    score: float

    def citation(self) -> dict:
        return {
            "document": self.doc_id,
            "title": self.title,
            "chunk_id": self.chunk_id,
            "score": round(self.score, 4),
            "text": self.text[:300],
        }


class RagStore:
    def __init__(self, dim: int = 512) -> None:
        self.dim = dim
        self._rows: list[tuple[Hit, list[float]]] = []
        self._documents: set[str] = set()

    def add_document(self, doc_id: str, title: str, text: str) -> list[str]:
        chunks = chunk_text(text)
        if not chunks:
            return []
        # Re-ingesting a doc_id replaces its old chunks. Without this, the
        # documents set shows 1 while chunks keeps growing and chunk IDs clash.
        self._rows = [(h, v) for h, v in self._rows if h.doc_id != doc_id]
        self._documents.add(doc_id)
        ids: list[str] = []
        for i, chunk in enumerate(chunks):
            chunk_id = f"{doc_id}#{i:04d}"
            hit = Hit(doc_id=doc_id, title=title or doc_id, chunk_id=chunk_id,
                      text=chunk, score=0.0)
            self._rows.append((hit, embed(chunk, self.dim)))
            ids.append(chunk_id)
        return ids

    def search(self, question: str, top_k: int = 3) -> list[Hit]:
        if not self._rows:
            return []
        query = embed(question, self.dim)
        scored: list[Hit] = []
        for hit, vector in self._rows:
            score = sum(a * b for a, b in zip(query, vector))
            if score > 0:
                scored.append(Hit(hit.doc_id, hit.title, hit.chunk_id, hit.text, score))
        scored.sort(key=lambda h: h.score, reverse=True)
        return scored[:top_k]

    def stats(self) -> dict:
        return {"documents": len(self._documents), "chunks": len(self._rows),
                "dimension": self.dim}
