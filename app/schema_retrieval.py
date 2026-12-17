from __future__ import annotations

from collections.abc import Sequence

from .hybrid import BM25, HybridIndex, tokenize  # noqa: F401
from .schema_catalog import KEYWORDS, TABLE_DESCRIPTIONS, select_tables


def table_document(table: str, info: dict) -> str:
    parts = [table, TABLE_DESCRIPTIONS.get(table, "")]
    parts.extend(column["name"] for column in info["columns"])
    parts.extend(KEYWORDS.get(table, []))
    return " ".join(parts)


def table_documents(schema: dict[str, dict]) -> list[tuple[str, str]]:
    return [(table, table_document(table, schema[table])) for table in schema]


class BM25Retriever:
    def __init__(self, schema: dict[str, dict], k1: float = 1.5, b: float = 0.75):
        self.tables = list(schema)
        self.index = BM25(table_documents(schema), k1=k1, b=b)

    def search(self, query: str, k: int = 6) -> list[tuple[float, str]]:
        return self.index.search(query, k=k)


def build_fk_graph(schema: dict[str, dict]) -> dict[str, set[str]]:
    graph: dict[str, set[str]] = {table: set() for table in schema}
    for table, info in schema.items():
        for foreign_key in info["foreign_keys"]:
            target = foreign_key["table"]
            if target in graph and target != table:
                graph[table].add(target)
                graph[target].add(table)
    return graph


def _neighbor_priority(table: str) -> tuple[int, str]:
    # Fact tables first: analytical questions often need refunds/order items.
    return (0 if table.startswith("fact_") else 1, table)


def retrieve_tables(
    question: str,
    schema: dict[str, dict],
    top_k: int = 6,
    expand: bool = True,
    retriever: BM25Retriever | None = None,
    mode: str = "hybrid",
    required_tables: Sequence[str] | None = None,
) -> list[str]:
    selected: list[str] = []
    for table in required_tables or ():
        if table in schema and table not in selected:
            selected.append(table)

    if mode == "bm25":
        retriever = retriever or BM25Retriever(schema)
        hits = retriever.search(question, k=top_k)
        seeds = [table for score, table in hits if score > 0]
    else:
        index = HybridIndex(table_documents(schema))
        seeds = [hit.doc_id for hit in index.search(question, k=top_k, mode=mode)]
    if not seeds and not selected:
        return select_tables(question, schema, limit=top_k)

    for table in seeds:
        if table not in selected:
            selected.append(table)

    if expand and len(selected) < top_k:
        graph = build_fk_graph(schema)
        changed = True
        while changed and len(selected) < top_k:
            changed = False
            for table in list(selected):
                for neighbor in sorted(graph.get(table, set()), key=_neighbor_priority):
                    if neighbor not in selected and len(selected) < top_k:
                        selected.append(neighbor)
                        changed = True

    return selected[:top_k]
