"""Traces, métricas e o feedback do gerente, por OTLP (ADR 0010).

A exportação só liga com um coletor configurado pelas variáveis padrão do
OpenTelemetry (OTEL_EXPORTER_OTLP_ENDPOINT e afins). Sem elas, os provedores
globais ficam no-op e nada sai do processo.

Nada de conteúdo vai para a telemetria: nem a fala do gerente, nem os fatos,
nem o texto do LLM, nem ids de cliente, caso ou transação. Só nomes de etapa,
valores de conjuntos fechados, durações e contagens.
"""

import logging
import os
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any, Literal

from langgraph.errors import GraphInterrupt
from opentelemetry import logs, metrics, trace
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import NonRecordingSpan, Span, SpanContext, SpanKind, StatusCode
from opentelemetry.util.types import AttributeValue

SERVICE_NAME = "assistente-agente"
# O nome do fluxo nos spans: baixa cardinalidade, como a convenção pede.
WORKFLOW_NAME = "assistente-gerente"
INSTRUMENTATION_NAME = "assistant"

ENDPOINT_VARS = (
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
    "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT",
    "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT",
)
# Na demo, um painel que só muda a cada minuto (o padrão do SDK) parece
# parado. OTEL_METRIC_EXPORT_INTERVAL continua mandando quando definida.
DEFAULT_METRIC_INTERVAL_MS = 10_000

# O coletor é local: um envio que passa disso não vai chegar. Sem o prazo,
# o exportador tenta de novo por até 10 s a cada sinal, e o CLI leva quase
# meio minuto para sair com o coletor desligado. OTEL_EXPORTER_OTLP_TIMEOUT
# continua mandando quando definida.
DEFAULT_EXPORT_TIMEOUT_S = 2.0

# Os buckets que a convenção de GenAI recomenda para durações de cliente.
DURATION_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60)

type RoundKind = Literal["open", "utterance", "close", "resume", "refresh"]
type ReplySource = Literal["llm", "fixed"]

# Os provedores são resolvidos na hora do uso: estes objetos passam a
# exportar quando setup() registra os provedores globais.
_tracer = trace.get_tracer(INSTRUMENTATION_NAME)
_meter = metrics.get_meter(INSTRUMENTATION_NAME)

_round_duration = _meter.create_histogram(
    "assistente.round.duration",
    unit="s",
    description="Duração de uma execução do grafo do atendimento.",
    explicit_bucket_boundaries_advisory=DURATION_BUCKETS,
)
_node_duration = _meter.create_histogram(
    "assistente.node.duration",
    unit="s",
    description="Duração de um nó do grafo do atendimento.",
    explicit_bucket_boundaries_advisory=DURATION_BUCKETS,
)
_llm_duration = _meter.create_histogram(
    "gen_ai.client.inference.duration",
    unit="s",
    description="Duração de uma chamada de inferência, do lado do cliente.",
    explicit_bucket_boundaries_advisory=DURATION_BUCKETS,
)
_input_tokens = _meter.create_counter(
    "gen_ai.client.inference.usage.input_tokens",
    unit="{token}",
    description="Tokens de entrada das chamadas de inferência.",
)
_output_tokens = _meter.create_counter(
    "gen_ai.client.inference.usage.output_tokens",
    unit="{token}",
    description="Tokens de saída das chamadas de inferência, com os de raciocínio.",
)
_feedback = _meter.create_counter(
    "assistente.suggestion.feedback",
    unit="{feedback}",
    description="Avaliações do gerente sobre a fala sugerida.",
)

_exporting = False


def enabled(env: Mapping[str, str]) -> bool:
    """Diz se há um coletor configurado nas variáveis do OpenTelemetry."""
    if env.get("OTEL_SDK_DISABLED", "").strip().lower() == "true":
        return False
    return any(env.get(name, "").strip() for name in ENDPOINT_VARS)


def setup(version: str, env: Mapping[str, str] | None = None) -> Callable[[], None]:
    """Registra os provedores globais com exportação OTLP e devolve o encerramento.

    Sem coletor configurado, não registra nada e o encerramento não faz nada.
    Os exportadores leem o destino direto das variáveis OTEL_* do processo.
    """
    global _exporting
    env = os.environ if env is None else env
    if not enabled(env):
        return lambda: None

    # O terminal é do gerente: uma falha de exportação não muda o
    # atendimento e não pode aparecer no meio da conversa.
    logging.getLogger("opentelemetry").setLevel(logging.CRITICAL)

    timeout = None if env.get("OTEL_EXPORTER_OTLP_TIMEOUT", "").strip() else DEFAULT_EXPORT_TIMEOUT_S
    resource = Resource.create({"service.name": SERVICE_NAME, "service.version": version})
    tracers = TracerProvider(resource=resource)
    tracers.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(timeout=timeout)))
    interval = None if env.get("OTEL_METRIC_EXPORT_INTERVAL", "").strip() else DEFAULT_METRIC_INTERVAL_MS
    meters = MeterProvider(
        resource=resource,
        metric_readers=[
            PeriodicExportingMetricReader(OTLPMetricExporter(timeout=timeout), export_interval_millis=interval)
        ],
    )
    loggers = LoggerProvider(resource=resource)
    loggers.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter(timeout=timeout)))

    # Globais porque o SDK de MCP e o da Anthropic criam os spans deles com
    # o provedor registrado: é o que põe tudo no mesmo trace.
    trace.set_tracer_provider(tracers)
    metrics.set_meter_provider(meters)
    logs.set_logger_provider(loggers)
    _exporting = True

    def shutdown() -> None:
        # Envia o que ficou no buffer antes de o processo sair.
        tracers.shutdown()
        meters.shutdown()
        loggers.shutdown()

    return shutdown


@contextmanager
def round_span(kind: RoundKind) -> Iterator[Span]:
    """O span e a métrica de uma execução do grafo.

    A convenção de GenAI chama de invoke_workflow o fluxo definido pela
    aplicação, como um StateGraph do LangGraph. Uma execução, e não uma fala
    do gerente: o tempo que ele leva para aprovar não entra na latência.
    """
    attributes: dict[str, AttributeValue] = {
        "gen_ai.operation.name": "invoke_workflow",
        "gen_ai.agent.name": WORKFLOW_NAME,
        "assistente.round.kind": kind,
    }
    with _measured(
        f"invoke_workflow {WORKFLOW_NAME}", attributes, _round_duration, metric_keys=("assistente.round.kind",)
    ) as span:
        yield span


def annotate_round(span: Span, out: Mapping[str, Any]) -> None:
    """O resultado da rodada no span: só valores de conjuntos fechados."""
    if intent := out.get("intent"):
        span.set_attribute("assistente.round.intent", intent)
    if reply := out.get("reply"):
        span.set_attribute("assistente.reply.source", reply.source)
    if proposal := out.get("proposal"):
        span.set_attribute("assistente.proposal.kind", proposal.kind)
    if result := out.get("result"):
        span.set_attribute("assistente.action.outcome", result.outcome)
    span.set_attribute("assistente.round.interrupted", bool(out.get("__interrupt__")))


@contextmanager
def node_span(name: str) -> Iterator[Span]:
    """O span e a métrica de um nó do grafo. A convenção não define este nível."""
    with _measured(
        f"node {name}", {"assistente.graph.node": name}, _node_duration, metric_keys=("assistente.graph.node",)
    ) as span:
        yield span


@contextmanager
def _measured(
    name: str,
    attributes: Mapping[str, AttributeValue],
    histogram: metrics.Histogram,
    metric_keys: tuple[str, ...],
) -> Iterator[Span]:
    start = time.monotonic()
    error_type: str | None = None
    with _tracer.start_as_current_span(
        name,
        kind=SpanKind.INTERNAL,
        attributes=attributes,
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except GraphInterrupt:
            # A pausa para aprovação chega como exceção do LangGraph, e não é erro.
            span.set_attribute("assistente.interrupted", True)
            raise
        except BaseException as err:
            # Só o tipo: a mensagem de um erro pode trazer um dado do caso.
            error_type = type(err).__qualname__
            span.set_attribute("error.type", error_type)
            span.set_status(StatusCode.ERROR)
            raise
        finally:
            metric_attributes = {key: attributes[key] for key in metric_keys}
            if error_type is not None:
                metric_attributes["error.type"] = error_type
            histogram.record(time.monotonic() - start, metric_attributes)


def record_llm_call(
    *,
    stage: str,
    model: str,
    prompt_version: str,
    duration_s: float,
    input_tokens: int | None,
    output_tokens: int | None,
    error_type: str | None,
) -> None:
    """As métricas de uma chamada ao modelo. O span vem do próprio SDK da Anthropic."""
    attributes: dict[str, AttributeValue] = {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": "anthropic",
        "gen_ai.request.model": model,
        "assistente.llm.stage": stage,
        "assistente.prompt.version": prompt_version,
    }
    if error_type is not None:
        attributes["error.type"] = error_type
    _llm_duration.record(duration_s, attributes)
    tokens = {**attributes, "gen_ai.token.modality": "text"}
    tokens.pop("error.type", None)
    if input_tokens is not None:
        _input_tokens.add(input_tokens, tokens)
    if output_tokens is not None:
        _output_tokens.add(output_tokens, tokens)


def record_feedback(
    span_context: SpanContext, *, useful: bool, source: ReplySource, prompt_version: str | None
) -> bool:
    """A avaliação do gerente sobre uma fala sugerida. Devolve se ela foi enviada.

    Sai como o evento gen_ai.evaluation.result da convenção, ligado ao span
    da rodada que sugeriu a fala. O span já terminou quando o gerente avalia,
    então o evento vai como log com o contexto dele, e não como evento no
    span. O contador alimenta o dashboard.
    """
    label = "useful" if useful else "not_useful"
    attributes: dict[str, AttributeValue] = {
        "gen_ai.evaluation.name": "manager_feedback",
        "gen_ai.evaluation.score.label": label,
        "gen_ai.evaluation.score.value": 1.0 if useful else 0.0,
        "assistente.reply.source": source,
    }
    if prompt_version is not None:
        attributes["assistente.prompt.version"] = prompt_version
    context = trace.set_span_in_context(NonRecordingSpan(span_context))
    logs.get_logger(INSTRUMENTATION_NAME).emit(
        event_name="gen_ai.evaluation.result", context=context, attributes=attributes
    )
    metric_attributes = {k: v for k, v in attributes.items() if k != "gen_ai.evaluation.score.value"}
    _feedback.add(1, metric_attributes)
    return _exporting
