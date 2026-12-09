from app.hybrid import HybridIndex
from app.schema_catalog import load_schema
from app.schema_retrieval import retrieve_tables

DOCUMENTS = [
    ("gmv", "GMV 成交额 销售额 订单 net_amount"),
    ("refund", "退款率 退款金额 refund_amount 退款"),
    ("margin", "毛利率 成本 gross_margin 成本占比"),
]


def test_vector_and_keyword_hit_same_doc():
    index = HybridIndex(DOCUMENTS)
    hits = index.search("退款率怎么算", k=2)
    assert hits[0].doc_id == "refund"
    assert hits[0].bm25_rank is not None
    assert hits[0].vector_rank is not None


def test_modes_differ_in_ranking_source():
    index = HybridIndex(DOCUMENTS)
    bm25 = index.search("毛利率", k=1, mode="bm25")[0]
    vector = index.search("毛利率", k=1, mode="vector")[0]
    assert bm25.bm25_rank == 1 and bm25.vector_rank is None
    assert vector.vector_rank == 1 and vector.bm25_rank is None


def test_hybrid_table_retrieval_keeps_schema_quality():
    from app.config import Settings

    schema = load_schema(Settings().db_path)
    hybrid = retrieve_tables("上月 GMV 是多少？", schema, top_k=6, mode="hybrid")
    keyword = retrieve_tables("上月 GMV 是多少？", schema, top_k=6, mode="bm25")
    assert "fact_orders" in hybrid and "fact_orders" in keyword
    assert "dim_dates" in hybrid
