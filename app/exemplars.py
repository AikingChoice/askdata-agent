from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .hybrid import HybridIndex


@dataclass(frozen=True)
class Exemplar:
    id: str
    question: str
    sql: str
    tags: tuple[str, ...]


def load_exemplars(path: Path) -> list[Exemplar]:
    if not path.exists():
        return []
    exemplars = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        exemplars.append(
            Exemplar(
                id=item["id"],
                question=item["question"],
                sql=item["sql"],
                tags=tuple(item.get("tags", [])),
            )
        )
    return exemplars


def format_exemplars(items: list[Exemplar]) -> str:
    if not items:
        return ""
    blocks = []
    for item in items:
        blocks.append(f"### 示例 {item.id}（{item.question}）\n{item.sql}")
    return "\n\n".join(blocks)


class ExemplarIndex:
    def __init__(self, exemplars: list[Exemplar]):
        self.exemplars = {item.id: item for item in exemplars}
        documents = [
            (item.id, f"{item.question} {' '.join(item.tags)}")
            for item in exemplars
        ]
        self.index = HybridIndex(documents) if documents else None

    def search(self, question: str, k: int = 2, min_score: float = 0.015) -> list[Exemplar]:
        if not self.index:
            return []
        hits = self.index.search(question, k=k, mode="hybrid")
        return [
            self.exemplars[hit.doc_id]
            for hit in hits
            if hit.score >= min_score
        ]
