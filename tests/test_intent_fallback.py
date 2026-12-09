from app.config import Settings
from app.llm import MockLLM
from app.metrics import load_metrics
from app.pipeline import AskPipeline
from app.schema_catalog import load_schema
from app.semantic import analyze_question
from app.semantic_layer import SemanticLayer


def layer() -> SemanticLayer:
    settings = Settings(llm_mode="mock")
    return SemanticLayer(load_metrics(settings.metrics_path))


def pipeline(llm, **overrides) -> AskPipeline:
    settings = Settings(llm_mode="mock", **overrides)
    return AskPipeline(
        settings,
        load_schema(settings.db_path),
        load_metrics(settings.metrics_path),
        llm,
    )


class DefinitionLLM(MockLLM):
    def classify_intent(self, question: str, metrics_text: str = "") -> dict:
        self.last_usage = {
            "prompt_tokens": 120,
            "completion_tokens": 12,
            "total_tokens": 132,
            "ms": 1,
        }
        return {"intent": "definition", "metric": "gmv"}


class OutOfScopeLLM(MockLLM):
    def classify_intent(self, question: str, metrics_text: str = "") -> dict:
        self.last_usage = {}
        return {"intent": "out_of_scope", "metric": None}


class BrokenLLM(MockLLM):
    def classify_intent(self, question: str, metrics_text: str = "") -> dict:
        raise RuntimeError("classifier unavailable")


def test_what_is_metric_routes_to_knowledge():
    analysis = analyze_question("你好，什么是GMV？", load_metrics(Settings().metrics_path), layer())
    assert analysis.route == "knowledge"
    assert analysis.reason == "metric_definition"
    assert analysis.metric == "gmv"


def test_definition_with_polite_prefix_and_suffix():
    analysis = analyze_question("请问订单数是什么意思？", load_metrics(Settings().metrics_path), layer())
    assert analysis.route == "knowledge"
    assert analysis.metric == "order_count"


def test_analytical_question_is_not_treated_as_definition():
    analysis = analyze_question(
        "本月销售额最高的品类是什么？", load_metrics(Settings().metrics_path), layer()
    )
    assert analysis.route == "sql"


def test_llm_fallback_maps_definition():
    result = pipeline(DefinitionLLM()).ask("GMV 大概是个啥")
    assert result["route"] == "knowledge"
    assert result["analysis"]["reason"] == "definition_fallback"
    assert result["usage"]["calls"] == 1
    assert result["usage"]["prompt_tokens"] == 120


def test_llm_fallback_refuses_out_of_scope():
    result = pipeline(OutOfScopeLLM()).ask("今天天气怎么样")
    assert result["route"] == "refuse"
    assert result["analysis"]["reason"] == "out_of_scope"


def test_llm_fallback_failure_keeps_rule_result():
    result = pipeline(BrokenLLM()).ask("GMV 大概是个啥")
    assert result["route"] == "clarify"
    assert result["usage"]["calls"] == 0


def test_llm_fallback_call_is_counted_even_without_route_change():
    result = pipeline(MockLLM()).ask("GMV 大概是个啥")
    assert result["route"] == "clarify"
    assert result["usage"]["calls"] == 1


def test_llm_fallback_can_be_disabled():
    result = pipeline(DefinitionLLM(), enable_intent_fallback=False).ask("GMV 大概是个啥")
    assert result["route"] == "clarify"
