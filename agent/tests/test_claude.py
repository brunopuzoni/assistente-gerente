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

from assistant.bank import UnavailableError
from assistant.claude import MAX_TOOL_CALLS, OPEN_TELEMETRY, ClaudeLLM
from assistant.config import Settings
from assistant.contract import (
    CustomerForCustomer,
    CustomerForManager,
    ForCustomer,
    GuidanceForCustomer,
    HandoffForCustomer,
    Message,
    Passage,
    PaymentForCustomer,
    PaymentForManager,
)
from assistant.llm import INTENTS, LLMUnavailableError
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

HELD = PaymentForCustomer(
    amount_cents=350000, recipient_name="Loja Exemplo", paid_at=PAID_AT, status_label="Em análise"
)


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


def tool_use(limit: object, use_id: str = "toolu_1", name: str = "list_recent_payments") -> dict[str, Any]:
    return {"type": "tool_use", "id": use_id, "name": name, "input": {"limit": limit}}


def in_order(*bodies: dict[str, Any]) -> FakeAPI:
    """Responde cada requisição com a próxima resposta da lista."""
    pending = list(bodies)
    return FakeAPI(lambda _: httpx2.Response(200, json=pending.pop(0)))


OTHER_PAYMENT = PaymentForCustomer(
    amount_cents=12000, recipient_name="Maria Duarte", paid_at=PAID_AT, status_label="Concluída"
)


MED = Passage(
    id="gdn_med01",
    title="Devolução pelo MED",
    text="Quem foi vítima de golpe pode pedir a devolução de um PIX pelo app em até 80 dias.",
    rank=1,
)


class FakeLookup:
    def __init__(self, down: bool = False, passages: tuple[Passage, ...] = (MED,)) -> None:
        self.down = down
        self.passages = passages
        self.limits: list[int] = []
        self.queries: list[str] = []

    async def recent_payments(self, limit: int) -> list[PaymentForCustomer]:
        self.limits.append(limit)
        if self.down:
            raise UnavailableError("banco fora do ar")
        return [OTHER_PAYMENT]

    async def search_guidance(self, query: str) -> GuidanceForCustomer:
        self.queries.append(query)
        return GuidanceForCustomer(passages=self.passages)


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

    assert await api.llm().classify("Ela quer saber quando o dinheiro cai", HELD) == "deadline_question"

    body = api.bodies[0]
    assert body["model"] == "classifier-model"
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema"
    sent = body["messages"][0]["content"]
    assert "Ela quer saber quando o dinheiro cai" in sent
    # Sem o PIX do atendimento, uma pergunta sobre outro pagamento parecia sobre ele.
    assert "PIX de R$ 3.500,00 para Loja Exemplo" in sent


@pytest.mark.anyio
async def test_classify_schema_limits_the_intent_to_the_closed_set() -> None:
    api = answering(message([text('{"intent": "other"}')]))

    await api.llm().classify("Bom dia", HELD)

    schema = api.bodies[0]["output_config"]["format"]["schema"]
    intent = json.dumps(schema)
    for name in INTENTS:
        assert name in intent


CONVERSATION = HandoffForCustomer(
    messages=(
        Message(author="customer", sent_at=PAID_AT, text="Perdi o dinheiro? A obra começa amanhã."),
        Message(author="app", sent_at=PAID_AT, text="O valor não foi perdido. A análise termina em até 72 horas."),
    )
)


@pytest.mark.anyio
async def test_summary_returns_the_two_lists_from_the_conversation() -> None:
    api = answering(
        message([text('{"customer_said": ["Teme ter perdido o dinheiro"], "app_told": ["Análise em até 72 horas"]}')])
    )

    summary = await api.llm().summarize_handoff(CONVERSATION)

    assert summary.customer_said == ("Teme ter perdido o dinheiro",)
    assert summary.app_told == ("Análise em até 72 horas",)
    body = api.bodies[0]
    assert body["model"] == "reply-model"
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "Perdi o dinheiro? A obra começa amanhã." in body["messages"][0]["content"]


@pytest.mark.anyio
async def test_a_summary_out_of_its_limits_is_unavailable() -> None:
    seven = json.dumps({"customer_said": list("abcdefg"), "app_told": []})
    api = answering(message([text(seven)]))

    with pytest.raises(LLMUnavailableError):
        await api.llm().summarize_handoff(CONVERSATION)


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
async def test_answer_without_lookups_returns_the_text() -> None:
    api = answering(message([text("O PIX de ontem já foi concluído.")]))
    lookup = FakeLookup()

    reply = await api.llm().answer_question("Ela quer saber do PIX de ontem", FACTS, lookup)

    assert reply == "O PIX de ontem já foi concluído."
    assert lookup.limits == []
    body = api.bodies[0]
    assert body["model"] == "reply-model"
    assert body["output_config"]["effort"] == "medium"
    assert body["tool_choice"] == {"type": "auto"}
    assert [tool["name"] for tool in body["tools"]] == ["list_recent_payments", "search_guidance"]


@pytest.mark.anyio
async def test_answer_reads_the_payments_and_sends_them_back() -> None:
    api = in_order(
        message([tool_use(3)], stop_reason="tool_use"),
        message([text("O PIX para Maria Duarte já foi concluído.")]),
    )
    lookup = FakeLookup()

    reply = await api.llm().answer_question("Ela quer saber do PIX para a mãe", FACTS, lookup)

    assert reply == "O PIX para Maria Duarte já foi concluído."
    assert lookup.limits == [3]
    second = api.bodies[1]["messages"]
    assert second[1]["role"] == "assistant"
    assert second[1]["content"][0]["id"] == "toolu_1"
    result = second[2]["content"][0]
    assert result["type"] == "tool_result"
    assert result["tool_use_id"] == "toolu_1"
    assert "R$ 120,00 para Maria Duarte" in result["content"]
    assert "is_error" not in result


def search(query: object, use_id: str = "toolu_1") -> dict[str, Any]:
    return {"type": "tool_use", "id": use_id, "name": "search_guidance", "input": {"query": query}}


@pytest.mark.anyio
async def test_answer_searches_the_guidance_and_sees_the_ids() -> None:
    api = in_order(
        message([search("devolução MED golpe")], stop_reason="tool_use"),
        message([text("Você pode pedir a devolução pelo app em até 80 dias [gdn_med01].")]),
    )
    lookup = FakeLookup()

    reply = await api.llm().answer_question("Ela caiu num golpe, dá para pedir o dinheiro de volta?", FACTS, lookup)

    # O marcador volta como o modelo escreveu: quem o tira do texto é o nó.
    assert reply.endswith("[gdn_med01].")
    assert lookup.queries == ["devolução MED golpe"]
    result = api.bodies[1]["messages"][2]["content"][0]
    assert "[gdn_med01] Devolução pelo MED: Quem foi vítima de golpe" in result["content"]


@pytest.mark.anyio
async def test_a_search_without_passages_tells_the_model() -> None:
    api = in_order(message([search("cheque especial")], stop_reason="tool_use"), message([text("Fala.")]))

    await api.llm().answer_question("E o cheque especial?", FACTS, FakeLookup(passages=()))

    result = api.bodies[1]["messages"][2]["content"][0]
    assert result["content"] == "Nenhum trecho encontrado na base para esta busca."
    assert "is_error" not in result


@pytest.mark.anyio
@pytest.mark.parametrize("query", ["ab", "x" * 301, 3], ids=["short", "long", "number"])
async def test_a_bad_search_goes_back_as_an_error(query: object) -> None:
    api = in_order(message([search(query)], stop_reason="tool_use"), message([text("Fala.")]))
    lookup = FakeLookup()

    await api.llm().answer_question("Ela quer saber do MED", FACTS, lookup)

    assert lookup.queries == []
    assert api.bodies[1]["messages"][2]["content"][0]["is_error"] is True


@pytest.mark.anyio
async def test_answer_stops_reading_at_the_limit() -> None:
    reads = [message([tool_use(1, use_id=f"toolu_{i}")], stop_reason="tool_use") for i in range(MAX_TOOL_CALLS)]
    api = in_order(*reads, message([text("Consigo confirmar só o PIX em análise.")]))
    lookup = FakeLookup()

    reply = await api.llm().answer_question("Ela quer saber de tudo", FACTS, lookup)

    assert reply == "Consigo confirmar só o PIX em análise."
    assert len(lookup.limits) == MAX_TOOL_CALLS
    assert [body["tool_choice"]["type"] for body in api.bodies] == ["auto"] * MAX_TOOL_CALLS + ["none"]
    # A tool continua declarada: o histórico tem tool_use e precisa dela.
    assert api.bodies[-1]["tools"]


@pytest.mark.anyio
async def test_extra_reads_in_one_turn_are_refused_past_the_limit() -> None:
    uses = [tool_use(1, use_id=f"toolu_{i}") for i in range(MAX_TOOL_CALLS + 1)]
    api = in_order(message(uses, stop_reason="tool_use"), message([text("Fala.")]))
    lookup = FakeLookup()

    await api.llm().answer_question("Ela quer saber de tudo", FACTS, lookup)

    assert len(lookup.limits) == MAX_TOOL_CALLS
    results = api.bodies[1]["messages"][2]["content"]
    assert [r.get("is_error", False) for r in results] == [False] * MAX_TOOL_CALLS + [True]
    assert api.bodies[1]["tool_choice"] == {"type": "none"}


@pytest.mark.anyio
@pytest.mark.parametrize(
    "use",
    [tool_use(0), tool_use(11), tool_use("3"), tool_use(3, name="cancel_held_payment")],
    ids=["zero", "too_many", "text", "unknown_tool"],
)
async def test_a_bad_tool_call_goes_back_as_an_error(use: dict[str, Any]) -> None:
    api = in_order(message([use], stop_reason="tool_use"), message([text("Fala.")]))
    lookup = FakeLookup()

    await api.llm().answer_question("Ela quer saber do PIX de ontem", FACTS, lookup)

    assert lookup.limits == []
    assert api.bodies[1]["messages"][2]["content"][0]["is_error"] is True


@pytest.mark.anyio
async def test_a_refusal_in_the_loop_is_unavailable() -> None:
    api = in_order(message([tool_use(3)], stop_reason="tool_use"), message([], stop_reason="refusal"))

    with pytest.raises(LLMUnavailableError):
        await api.llm().answer_question("Ela quer saber do PIX de ontem", FACTS, FakeLookup())


@pytest.mark.anyio
async def test_a_bank_error_in_the_loop_is_not_hidden_as_an_llm_failure() -> None:
    api = in_order(message([tool_use(3)], stop_reason="tool_use"))

    with pytest.raises(UnavailableError):
        await api.llm().answer_question("Ela quer saber do PIX de ontem", FACTS, FakeLookup(down=True))


@pytest.mark.anyio
async def test_an_empty_reply_is_unavailable() -> None:
    api = answering(message([]))

    with pytest.raises(LLMUnavailableError):
        await api.llm().draft_reply("Ela quer saber o que houve", FACTS)


@pytest.mark.anyio
async def test_a_cut_classification_is_unavailable_not_a_crash() -> None:
    api = answering(message([text('{"intent": "dead')], stop_reason="max_tokens"))

    with pytest.raises(LLMUnavailableError):
        await api.llm().classify("Quando cai?", HELD)


@pytest.mark.anyio
@pytest.mark.parametrize("status", [400, 401, 429, 500, 529])
async def test_api_errors_are_unavailable(status: int) -> None:
    api = answering({"type": "error", "error": {"type": "api_error", "message": "falhou"}}, status=status)

    with pytest.raises(LLMUnavailableError):
        await api.llm().classify("Quando cai?", HELD)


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
    # A situação é a lida agora, e a conversa é de antes: se o antifraude
    # liberar o PIX no meio do atendimento, a fala segue a situação de agora.
    assert "Situação agora: Em análise" in rendered
    assert "Conversa da cliente com o app, antes do atendimento:" in rendered
    assert "350000" not in rendered


def test_guidance_reads_with_the_id_to_cite() -> None:
    rendered = render_facts([GuidanceForCustomer(passages=(MED,))])

    assert rendered.startswith("Trechos da base de conhecimento, que podem ser ditos à cliente:")
    assert "[gdn_med01] Devolução pelo MED: " in rendered
