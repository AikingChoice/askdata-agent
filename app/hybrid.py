from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
ASCII_RE = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    text = (text or "").lower()
    ascii_tokens = ASCII_RE.findall(text)
    cjk_chars = CJK_RE.findall(text)
    bigrams = [cjk_chars[i] + cjk_chars[i + 1] for i in range(len(cjk_chars) - 1)]
    return ascii_tokens + cjk_chars + bigrams


class BM25:
    def __init__(self, documents: list[tuple[str, str]], k1: float = 1.5, b: float = 0.75):
        self.ids = [doc_id for doc_id, _ in documents]
        self.k1 = k1
        self.b = b
        self.documents = [tokenize(text) for _, text in documents]
        self.doc_lengths = [len(tokens) for tokens in self.documents]
        self.avgdl = sum(self.doc_lengths) / max(len(self.doc_lengths), 1)
        self.term_frequencies = [Counter(tokens) for tokens in self.documents]
        document_frequency: Counter[str] = Counter()
        for tokens in self.documents:
            document_frequency.update(set(tokens))
        total = len(self.documents)
        self.idf = {
            term: math.log(1 + (total - frequency + 0.5) / (frequency + 0.5))
            for term, frequency in document_frequency.items()
        }

    def search(self, query: str, k: int = 6) -> list[tuple[float, str]]:
        query_tokens = tokenize(query)
        scored: list[tuple[float, str]] = []
        for index, frequencies in enumerate(self.term_frequencies):
            score = 0.0
            for term in query_tokens:
                frequency = frequencies.get(term, 0)
                if not frequency:
                    continue
                denominator = frequency + self.k1 * (
                    1 - self.b + self.b * self.doc_lengths[index] / self.avgdl
                )
                score += self.idf.get(term, 0.0) * frequency * (self.k1 + 1) / denominator
            if score > 0:
                scored.append((score, self.ids[index]))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return scored[:k]


class TfidfVectorizer:
    """本地 TF-IDF 向量，接口与 embedding 服务一致，可替换为远程向量模型。"""

    def __init__(self, documents: list[tuple[str, str]]):
        self.ids = [doc_id for doc_id, _ in documents]
        tokenized = [tokenize(text) for _, text in documents]
        document_frequency: Counter[str] = Counter()
        for tokens in tokenized:
            document_frequency.update(set(tokens))
        total = len(tokenized)
        self.idf = {
            term: math.log((1 + total) / (1 + frequency)) + 1.0
            for term, frequency in document_frequency.items()
        }
        self.vectors = [self._vector(tokens) for tokens in tokenized]

    def _vector(self, tokens: list[str]) -> dict[str, float]:
        counts = Counter(tokens)
        vector = {
            term: (1 + math.log(count)) * self.idf.get(term, 1.0)
            for term, count in counts.items()
        }
        norm = math.sqrt(sum(value * value for value in vector.values())) or 1.0
        return {term: value / norm for term, value in vector.items()}

    def search(self, query: str, k: int = 6) -> list[tuple[float, str]]:
        query_vector = self._vector(tokenize(query))
        scored: list[tuple[float, str]] = []
        for index, vector in enumerate(self.vectors):
            score = sum(
                value * vector.get(term, 0.0) for term, value in query_vector.items()
            )
            if score > 0:
                scored.append((score, self.ids[index]))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return scored[:k]


@dataclass(frozen=True)
class HybridHit:
    doc_id: str
    score: float
    bm25_rank: int | None
    vector_rank: int | None


class HybridIndex:
    def __init__(self, documents: list[tuple[str, str]], rrf_k: int = 60, bm25_weight: float = 1.0, vector_weight: float = 0.8):
        self.bm25 = BM25(documents)
        self.vectors = TfidfVectorizer(documents)
        self.rrf_k = rrf_k
        self.bm25_weight = bm25_weight
        self.vector_weight = vector_weight

    def search(self, query: str, k: int = 6, mode: str = "hybrid") -> list[HybridHit]:
        limit = max(k * 3, 10)
        keyword_hits = self.bm25.search(query, k=limit)
        vector_hits = self.vectors.search(query, k=limit)
        if mode == "bm25":
            return [HybridHit(doc, score, rank, None) for rank, (score, doc) in enumerate(keyword_hits[:k], 1)]
        if mode == "vector":
            return [HybridHit(doc, score, None, rank) for rank, (score, doc) in enumerate(vector_hits[:k], 1)]

        bm25_rank = {doc: rank for rank, (_, doc) in enumerate(keyword_hits, 1)}
        vector_rank = {doc: rank for rank, (_, doc) in enumerate(vector_hits, 1)}
        fused: dict[str, float] = {}
        for doc, rank in bm25_rank.items():
            fused[doc] = fused.get(doc, 0.0) + self.bm25_weight / (self.rrf_k + rank)
        for doc, rank in vector_rank.items():
            fused[doc] = fused.get(doc, 0.0) + self.vector_weight / (self.rrf_k + rank)
        ordered = sorted(fused.items(), key=lambda item: (-item[1], item[0]))[:k]
        return [
            HybridHit(doc, score, bm25_rank.get(doc), vector_rank.get(doc))
            for doc, score in ordered
        ]
