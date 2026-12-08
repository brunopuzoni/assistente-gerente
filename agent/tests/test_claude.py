"""O ClaudeLLM contra uma API falsa: nenhum teste chama o modelo de verdade.

O SDK real monta e envia as requisições, e um transporte do httpx2 responde
no lugar da Anthropic. Assim os testes conferem o que sai do agente (modelo,
prompt, o que entra nele) e como cada resposta ou falha volta.
"""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient

from assistant.claude import OPEN_TELEMETRY, ClaudeLLM
from assistant.config import Settings
from assistant.contract import (
    CustomerForCustomer,
    CustomerForManager,
    ForCustomer,
    HandoffForCustomer,
    Message,
    PaymentForCustomer,
    PaymentForManager,
)
from assistant.llm import LLMUnavailableError
from assistant.prompts import render_facts

type Handler = Callable[[httpx2.Request], httpx2.Response]

PAID_AT = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
FACTS: list[ForCustomer] = [
    HandoffForCustomer(
        messages=(Message(author="app", sent_at=PAID_AT, text="Seu PIX está em análise por até 72 horas."),)
    ),
    CustomerForCustomer(name="Helena Duarte", account_status="active"),
    PaymentForCustomer(amount_cents=350000, recipient_name="Loja Exemplo", paid_at=PAID_AT, status_label="Em análise"),
]


def message(content: list[dict[str, Any]], stop_reason: str = "end_turn") -> dict[str, Any]:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 20},
    }


def text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


class FakeAPI:
    """Responde no lugar da API e guarda o corpo de cada requisição."""

    def __init__(self, respond: Handler) -> None:
        self.respond = respond
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.bodies.append(json.loads(request.content))
        return self.respond(request)

    def llm(self) -> ClaudeLLM:
        client = AsyncAnthropic(
            api_key="sk-test",
            base_url="http://anthropic.test",
            max_retries=0,
            http_client=DefaultAsyncHttpxClient(transport=httpx2.MockTransport(self)),
            open_telemetry=OPEN_TELEMETRY,
        )
        return ClaudeLLM(client, classifier_model="classifier-model", reply_model="reply-model")


def answering(body: dict[str, Any], status: int = 200) -> FakeAPI:
    return FakeAPI(lambda _: httpx2.Response(status, json=body))


@pytest.mark.anyio
async def test_classify_returns_the_intent_from_the_structured_output() -> None:
    api = answering(message([text('{"intent": "deadline_question"}')]))

    assert await api.llm().classify("Ela quer saber quando o dinheiro cai") == "deadline_question"

    body = api.bodies[0]
    assert body["model"] == "classifier-model"
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "Ela quer saber quando o dinheiro cai" in body["messages"][0]["content"]


@pytest.mark.anyio
async def test_classify_schema_limits_the_intent_to_the_closed_set() -> None:
    api = answering(message([text('{"intent": "other"}')]))

    await api.llm().classify("Bom dia")

    schema = api.bodies[0]["output_config"]["format"]["schema"]
    intent = json.dumps(schema)
    for name in ("deadline_question", "account_question", "third_party_question", "cancel_request", "other"):
        assert name in intent


@pytest.mark.anyio
async def test_draft_reply_returns_the_text_and_uses_the_reply_model() -> None:
    api = answering(message([text("  O seu PIX está em análise.  ")]))

    reply = await api.llm().draft_reply("Ela quer saber o que houve", FACTS)

    assert reply == "O seu PIX está em análise."
    body = api.bodies[0]
    assert body["model"] == "reply-model"
    assert body["output_config"]["effort"] == "medium"
    assert "R$ 3.500,00" in body["messages"][0]["content"]


@pytest.mark.anyio
async def test_nothing_for_the_manager_reaches_the_reply_prompt() -> None:
    """Defesa em profundidade: o tipo já barra, o teste confere o que sai na rede."""
    manager = [
        CustomerForManager(segment="Uniclass", customer_since=PAID_AT.date()),
        PaymentForManager(status="held", hold_reason="alerta na conta de destino"),
    ]
    api = answering(message([text("Fala.")]))

    await api.llm().draft_reply("Ela quer saber o que houve", FACTS)

    sent = json.dumps(api.bodies[0], ensure_ascii=False)
    for section in manager:
        for value in section.model_dump(mode="json").values():
            assert str(value) not in sent


@pytest.mark.anyio
@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens", "pause_turn"])
async def test_a_reply_that_did_not_end_normally_is_unavailable(stop_reason: str) -> None:
    api = answering(message([text("Meia fa")], stop_reason=stop_reason))

    with pytest.raises(LLMUnavailableError):
        await api.llm().draft_reply("Ela quer saber o que houve", FACTS)


@pytest.mark.anyio
async def test_an_empty_reply_is_unavailable() -> None:
    api = answering(message([]))

    with pytest.raises(LLMUnavailableError):
        await api.llm().draft_reply("Ela quer saber o que houve", FACTS)


@pytest.mark.anyio
async def test_a_cut_classification_is_unavailable_not_a_crash() -> None:
    api = answering(message([text('{"intent": "dead')], stop_reason="max_tokens"))

    with pytest.raises(LLMUnavailableError):
        await api.llm().classify("Quando cai?")


@pytest.mark.anyio
@pytest.mark.parametrize("status", [400, 401, 429, 500, 529])
async def test_api_errors_are_unavailable(status: int) -> None:
    api = answering({"type": "error", "error": {"type": "api_error", "message": "falhou"}}, status=status)

    with pytest.raises(LLMUnavailableError):
        await api.llm().classify("Quando cai?")


@pytest.mark.anyio
async def test_a_timeout_is_unavailable() -> None:
    def timeout(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("lento demais", request=request)

    with pytest.raises(LLMUnavailableError):
        await FakeAPI(timeout).llm().draft_reply("Ela quer saber o que houve", FACTS)


def test_without_an_api_key_there_is_no_claude() -> None:
    assert ClaudeLLM.from_settings(Settings.from_env({"MCP_TOKEN": "tok"})) is None


def test_tracing_content_stays_off_whatever_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    # A variável ligaria o prompt e a resposta nos spans, com os fatos do caso.
    monkeypatch.setenv("ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE", "content")
    llm = ClaudeLLM.from_settings(Settings.from_env({"MCP_TOKEN": "tok", "ANTHROPIC_API_KEY": "sk-test"}))

    assert llm is not None
    options = llm._client.open_telemetry
    assert options["traces"]["content_mode"] == "metadata_only"
    assert options["propagation"] is False


def test_facts_read_as_the_customer_would() -> None:
    rendered = render_facts(FACTS)

    assert "R$ 3.500,00" in rendered
    assert "Loja Exemplo" in rendered
    assert "Conta: ativa" in rendered
    assert "App: Seu PIX está em análise por até 72 horas." in rendered
    assert "350000" not in rendered
