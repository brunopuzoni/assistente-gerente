"""A telemetria do agente com exportadores em memória (ADR 0010).

Os provedores globais só podem ser registrados uma vez por processo, então
este módulo registra os de memória uma vez e limpa o que foi gravado a cada
teste. Os SDKs de MCP e da Anthropic usam os mesmos provedores globais.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx2
import pytest
from opentelemetry import logs, metrics, trace
from opentelemetry.sdk.logs import LoggerProvider, ReadableLogRecord
from opentelemetry.sdk.logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
from opentelemetry.sdk.metrics import Counter, Histogram, MeterProvider
from opentelemetry.sdk.metrics.export import AggregationTemporality, InMemoryMetricReader
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from assistant import telemetry
from assistant.graph import CaseGraph
from assistant.llm import LLMUnavailableError
from assistant.nodes import Deps
from assistant.prompts import REPLY_PROMPT_VERSION
from tests.test_claude import FACTS, HELD, FakeAPI, message, text
from tests.test_cli import CASE, talk

ROUND = "invoke_workflow assistente-gerente"
QUESTION = "Quando o dinheiro cai?"


@dataclass
class Recorded:
    spans: InMemorySpanExporter
    metrics: InMemoryMetricReader
    logs: InMemoryLogRecordExporter
    data: Any = None

    def finished(self) -> Sequence[ReadableSpan]:
        return self.spans.get_finished_spans()

    def points(self, name: str) -> list[tuple[dict[str, Any], Any]]:
        """Os pontos da métrica no teste: atributos e o ponto.

        A leitura em delta esvazia o leitor, então ela é feita uma vez só.
        """
        if self.data is None:
            self.data = self.metrics.get_metrics_data()
        data = self.data
        found: list[tuple[dict[str, Any], Any]] = []
        for rm in data.resource_metrics if data else []:
            for sm in rm.scope_metrics:
                for m in sm.metrics:
                    if m.name == name:
                        found += [(dict(p.attributes or {}), p) for p in m.data.data_points]
        return found


@pytest.fixture(scope="session")
def _providers() -> Recorded:
    spans = InMemorySpanExporter()
    tracers = TracerProvider()
    tracers.add_span_processor(SimpleSpanProcessor(spans))
    trace.set_tracer_provider(tracers)
    # Delta: cada leitura traz só o que aconteceu desde a anterior.
    reader = InMemoryMetricReader(
        preferred_temporality=dict.fromkeys((Counter, Histogram), AggregationTemporality.DELTA)
    )
    metrics.set_meter_provider(MeterProvider(metric_readers=[reader]))
    records = InMemoryLogRecordExporter()
    loggers = LoggerProvider()
    loggers.add_log_record_processor(SimpleLogRecordProcessor(records))
    logs.set_logger_provider(loggers)
    return Recorded(spans, reader, records)


@pytest.fixture
def recorded(_providers: Recorded) -> Recorded:
    _providers.spans.clear()
    _providers.logs.clear()
    _providers.metrics.get_metrics_data()
    _providers.data = None
    return _providers


def by_name(spans: Sequence[ReadableSpan], name: str) -> list[ReadableSpan]:
    return [s for s in spans if s.name == name]


def children(spans: Sequence[ReadableSpan], parent: ReadableSpan) -> list[ReadableSpan]:
    return [s for s in spans if s.parent is not None and s.parent.span_id == parent.context.span_id]


@pytest.mark.parametrize(
    ("env", "want"),
    [
        ({}, False),
        ({"OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4318"}, True),
        ({"OTEL_EXPORTER_OTLP_LOGS_ENDPOINT": "http://localhost:4318/v1/logs"}, True),
        ({"OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4318", "OTEL_SDK_DISABLED": "TRUE"}, False),
        ({"OTEL_EXPORTER_OTLP_ENDPOINT": "  "}, False),
    ],
)
def test_enabled(env: dict[str, str], want: bool) -> None:
    assert telemetry.enabled(env) is want


def test_setup_without_collector_registers_nothing() -> None:
    shutdown = telemetry.setup("0", env={})
    shutdown()
    assert telemetry._exporting is False


@pytest.mark.anyio
async def test_a_round_is_one_trace_from_the_graph_to_the_mcp_calls(
    graph: CaseGraph, deps: Deps, recorded: Recorded
) -> None:
    await talk(graph, deps, QUESTION)

    spans = recorded.finished()
    rounds = by_name(spans, ROUND)
    assert [r.attributes["assistente.round.kind"] for r in rounds if r.attributes] == ["open", "utterance"]
    question = rounds[1]
    assert question.attributes is not None
    assert question.attributes["gen_ai.operation.name"] == "invoke_workflow"
    assert question.attributes["assistente.round.intent"] == "deadline_question"
    assert question.attributes["assistente.reply.source"] == "llm"

    nodes = {s.name for s in children(spans, question)}
    assert {"node start_round", "node load_case", "node classify", "node draft_reply", "node check_reply"} <= nodes

    # As chamadas ao banco caem dentro do nó que as fez. Aqui o servidor é o
    # fake em memória, no mesmo processo; a passagem pelo _meta até o
    # servidor Go é conferida no e2e com o coletor.
    load_case = next(s for s in children(spans, question) if s.name == "node load_case")
    calls = {s.name for s in children(spans, load_case)}
    # A transação é relida a cada rodada (o antifraude pode tê-la liberado).
    assert "tools/call get_payment" in calls


@pytest.mark.anyio
async def test_the_approval_pause_is_not_an_error(graph: CaseGraph, deps: Deps, recorded: Recorded) -> None:
    await talk(graph, deps, "Ela quer cancelar", "sim")

    spans = recorded.finished()
    approve = by_name(spans, "node approve")
    assert approve[0].attributes is not None
    assert approve[0].attributes["assistente.interrupted"] is True
    assert all(s.status.status_code != StatusCode.ERROR for s in spans if not s.name.startswith(("MCP", "tools/")))
    kinds = [r.attributes["assistente.round.kind"] for r in by_name(spans, ROUND) if r.attributes]
    assert kinds == ["open", "utterance", "resume"]
    resumed = by_name(spans, ROUND)[-1]
    assert resumed.attributes is not None
    assert resumed.attributes["assistente.action.outcome"] == "cancelled"


@pytest.mark.anyio
async def test_nothing_from_the_case_goes_to_telemetry(graph: CaseGraph, deps: Deps, recorded: Recorded) -> None:
    terminal = await talk(graph, deps, QUESTION, "/util")
    reply = terminal.output.split("Fala sugerida (assistente):\n  ", 1)[1].split("\n", 1)[0]

    values: list[str] = []
    for span in recorded.finished():
        if span.name.startswith(("MCP", "tools/")):
            continue  # os spans dos SDKs de MCP só levam método, tool e id da mensagem
        values += [str(v) for v in (span.attributes or {}).values()] + [span.name]
    for name in ("assistente.round.duration", "assistente.node.duration", "assistente.suggestion.feedback"):
        values += [str(v) for attrs, _ in recorded.points(name) for v in attrs.values()]
    values += [str(v) for r in recorded.logs.get_finished_logs() for v in (r.log_record.attributes or {}).values()]

    for secret in (CASE, QUESTION, reply):
        assert not [v for v in values if secret in v], secret


@pytest.mark.anyio
async def test_feedback_is_an_evaluation_event_tied_to_the_round(
    graph: CaseGraph, deps: Deps, recorded: Recorded, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(telemetry, "_exporting", True)
    terminal = await talk(graph, deps, "/util", QUESTION, "/nao-util", "/util")

    assert "A última rodada não sugeriu uma fala: não há o que avaliar." in terminal.output
    assert "Avaliação registrada: não útil." in terminal.output
    assert "Esta fala já foi avaliada." in terminal.output

    events: list[ReadableLogRecord] = list(recorded.logs.get_finished_logs())
    assert len(events) == 1
    event = events[0]
    assert event.log_record.event_name == "gen_ai.evaluation.result"
    assert event.log_record.attributes is not None
    assert event.log_record.attributes["gen_ai.evaluation.score.label"] == "not_useful"
    assert event.log_record.attributes["assistente.prompt.version"] == REPLY_PROMPT_VERSION

    question = by_name(recorded.finished(), ROUND)[1]
    assert event.log_record.trace_id == question.context.trace_id
    assert event.log_record.span_id == question.context.span_id

    points = recorded.points("assistente.suggestion.feedback")
    assert [(a["gen_ai.evaluation.score.label"], p.value) for a, p in points] == [("not_useful", 1)]


@pytest.mark.anyio
async def test_feedback_targets_only_the_latest_round(
    graph: CaseGraph, deps: Deps, recorded: Recorded, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(telemetry, "_exporting", True)
    # Uma fala sem intenção cadastrada no fake é classificada como other e não sugere fala.
    terminal = await talk(graph, deps, QUESTION, "/util", "Ela vai fechar a conta.", "/nao-util")

    assert "Avaliação registrada: útil." in terminal.output
    assert "A última rodada não sugeriu uma fala: não há o que avaliar." in terminal.output
    assert "Esta fala já foi avaliada." not in terminal.output
    labels = [
        (r.log_record.attributes or {}).get("gen_ai.evaluation.score.label") for r in recorded.logs.get_finished_logs()
    ]
    assert labels == ["useful"]


@pytest.mark.anyio
async def test_feedback_says_when_telemetry_is_off(graph: CaseGraph, deps: Deps, recorded: Recorded) -> None:
    terminal = await talk(graph, deps, QUESTION, "/util")
    assert "A telemetria está desligada: a avaliação não foi enviada." in terminal.output


@pytest.mark.anyio
async def test_round_and_node_durations_are_low_cardinality(graph: CaseGraph, deps: Deps, recorded: Recorded) -> None:
    await talk(graph, deps, QUESTION)

    rounds = recorded.points("assistente.round.duration")
    assert {a["assistente.round.kind"] for a, _ in rounds} == {"open", "utterance"}
    assert all(set(a) <= {"assistente.round.kind", "error.type"} for a, _ in rounds)
    nodes = recorded.points("assistente.node.duration")
    assert all(set(a) <= {"assistente.graph.node", "error.type"} for a, _ in nodes)
    assert "classify" in {a["assistente.graph.node"] for a, _ in nodes}


@pytest.mark.anyio
async def test_llm_calls_are_measured_by_stage(recorded: Recorded) -> None:
    api = FakeAPI(lambda _: httpx2.Response(200, json=message([text("Até sexta.")])))
    await api.llm().draft_reply(QUESTION, FACTS)

    durations = recorded.points("gen_ai.client.inference.duration")
    assert [a for a, _ in durations] == [
        {
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": "anthropic",
            "gen_ai.request.model": "reply-model",
            "assistente.llm.stage": "draft_reply",
            "assistente.prompt.version": REPLY_PROMPT_VERSION,
        }
    ]
    assert [p.value for _, p in recorded.points("gen_ai.client.inference.usage.input_tokens")] == [100]
    assert [p.value for _, p in recorded.points("gen_ai.client.inference.usage.output_tokens")] == [20]

    # O span é do próprio SDK, sem o prompt nem a resposta.
    sdk_spans = [s for s in recorded.finished() if (s.attributes or {}).get("gen_ai.provider.name") == "anthropic"]
    assert sdk_spans
    for span in sdk_spans:
        assert not {"gen_ai.input.messages", "gen_ai.output.messages", "gen_ai.system_instructions"} & set(
            span.attributes or {}
        )


@pytest.mark.anyio
async def test_a_failed_llm_call_carries_the_error_type(recorded: Recorded) -> None:
    api = FakeAPI(lambda _: httpx2.Response(500, json={"type": "error", "error": {"type": "api_error"}}))
    with pytest.raises(LLMUnavailableError):
        await api.llm().classify(QUESTION, HELD)

    [(attributes, _)] = recorded.points("gen_ai.client.inference.duration")
    assert attributes["error.type"] == "InternalServerError"
    assert recorded.points("gen_ai.client.inference.usage.input_tokens") == []
