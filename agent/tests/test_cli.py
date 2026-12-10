import io
from collections.abc import Callable, Iterable
from typing import Any

import pytest
from langgraph.types import Command
from mcp import Client

from assistant.bank import BankClient, NotFoundError, UnavailableError
from assistant.cli import CLOSE_AFTER_CANCEL_HINT, CLOSED_NOTICE, STALLED_NOTICE, Session, format_facts, main, read_line
from assistant.contract import CaseID, Handoff
from assistant.graph import CaseGraph, round_input, thread_config
from assistant.nodes import REJECTED_NOTICE, Deps
from tests.fake_server import FakeData, build_server
from tests.fakes import FakeClassifier, FakeLanguageModel, LostResponseBank

CASE = "case_01"


class Terminal:
    """O gerente de mentira: responde na ordem do roteiro e guarda o que foi mostrado."""

    def __init__(self, answers: Iterable[str | Callable[[], str]]) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []
        self.lines: list[str] = []

    async def ask(self, prompt: str) -> str | None:
        self.prompts.append(prompt)
        # Roteiro acabou: é o Ctrl-D.
        if not self.answers:
            return None
        # Uma função no roteiro muda o banco antes de responder, como algo
        # que acontece enquanto o gerente está na conversa.
        answer = self.answers.pop(0)
        return answer() if callable(answer) else answer

    def show(self, text: str) -> None:
        self.lines.append(text)

    @property
    def output(self) -> str:
        return "\n".join(self.lines)


async def talk(graph: CaseGraph, deps: Deps, *answers: str | Callable[[], str]) -> Terminal:
    terminal = Terminal(answers)
    await Session(graph, deps, CASE, terminal.ask, terminal.show).run()
    return terminal


@pytest.mark.anyio
async def test_manager_facts_stay_out_of_the_customer_block(bank: BankClient) -> None:
    handoff = await bank.get_handoff(CASE)
    customer = await bank.get_customer(handoff.for_manager.customer_id)
    payment = await bank.get_payment(handoff.for_manager.payment_id)

    customer_block, manager_block = format_facts(handoff, customer, payment, None).split("Só para o gerente:")

    assert "Em análise" in customer_block
    assert "Alertas registrados na conta de destino" not in customer_block
    assert "Alertas registrados na conta de destino" in manager_block


@pytest.mark.anyio
async def test_opening_shows_the_facts_and_a_question_gets_a_reply(graph: CaseGraph, deps: Deps) -> None:
    terminal = await talk(graph, deps, "Quando o dinheiro cai?", "/sair")

    assert "Pode ser dito à cliente:" in terminal.output
    assert "Fala sugerida (assistente):" in terminal.output


@pytest.mark.anyio
async def test_the_opening_shows_the_summary_and_the_conversation_on_request(graph: CaseGraph, deps: Deps) -> None:
    terminal = await talk(graph, deps, "/conversa", "/sair")
    opening, conversation = terminal.lines[0], terminal.lines[2]

    assert "A cliente disse:\n    - Teme ter perdido o dinheiro" in opening
    assert "O app já informou:\n    - A análise termina em até 72 horas" in opening
    assert "Conversa com o app" not in opening
    assert conversation.startswith("Conversa com o app (")
    assert "App:" in conversation


@pytest.mark.anyio
async def test_without_a_summary_the_opening_shows_the_whole_conversation(
    graph: CaseGraph, deps: Deps, model: FakeLanguageModel
) -> None:
    model.summarize_down = True

    terminal = await talk(graph, deps, "/sair")

    assert "Resumo da conversa" not in terminal.lines[0]
    assert "Conversa com o app (" in terminal.lines[0]


@pytest.mark.anyio
async def test_a_reply_shows_its_sources_and_the_briefing(
    graph: CaseGraph, deps: Deps, model: FakeLanguageModel
) -> None:
    model.reply = "A análise termina em até 72 horas [gdn_prz01]."

    terminal = await talk(graph, deps, "Quando o dinheiro cai?", "/sair")

    assert "  A análise termina em até 72 horas.\n" in terminal.output
    assert "  Fontes: gdn_prz01 (Prazo da análise de segurança)" in terminal.output
    customer_block, manager_block = terminal.output.split("Da base de conhecimento:")[1].split("Só para o gerente:")
    assert "[gdn_prz01] Prazo da análise de segurança" in customer_block
    assert "[gdn_prz02] O gerente não antecipa a análise: O gerente não tem como" in manager_block


@pytest.mark.anyio
async def test_facts_reread_the_payment_released_during_the_session(
    graph: CaseGraph, deps: Deps, data: FakeData
) -> None:
    def release() -> str:
        payment = data.payments["pay_01"]
        payment["for_manager"] = {"status": "released"}
        payment["for_customer"]["status_label"] = "Liberada"
        payment["for_customer"].pop("review_deadline", None)
        return "/fatos"

    terminal = await talk(graph, deps, release, "/sair")

    *_, warning, facts = terminal.lines
    assert warning.startswith("Atenção: A transação mudou durante o atendimento: estava retida e agora está liberada.")
    assert "Situação: Liberada" in facts
    assert "Estado da transação: released" in facts


@pytest.mark.anyio
async def test_cancel_runs_once_after_the_manager_says_yes(graph: CaseGraph, deps: Deps, data: FakeData) -> None:
    terminal = await talk(graph, deps, "Ela quer cancelar", "sim")

    assert "Proposta: cancelar o PIX" in terminal.output
    assert terminal.lines[-2:] == ["Aviso: Transação cancelada.", CLOSE_AFTER_CANCEL_HINT]
    assert len(data.effects("cancel_held_payment")) == 1


@pytest.mark.anyio
async def test_after_a_cancel_enter_closes_with_the_cancelled_outcome(
    graph: CaseGraph, deps: Deps, data: FakeData
) -> None:
    terminal = await talk(graph, deps, "Ela quer cancelar", "sim", "/encerrar", "", "Valor volta à cliente.", "sim")

    assert any("(Enter para 2)" in p for p in terminal.prompts)
    assert data.effects("record_case")[0]["outcome"] == "payment_cancelled"


@pytest.mark.anyio
@pytest.mark.parametrize("approve", ["sim", "não"], ids=["refused_by_the_bank", "refused_by_the_manager"])
async def test_without_a_cancel_nothing_is_suggested(
    graph: CaseGraph, deps: Deps, data: FakeData, approve: str
) -> None:
    if approve == "sim":
        data.payments["pay_01"]["for_manager"] = {"status": "released"}

    terminal = await talk(graph, deps, "Ela quer cancelar", approve, "/encerrar", "", "/sair")

    assert CLOSE_AFTER_CANCEL_HINT not in terminal.lines
    assert "Desfecho inválido. Nada foi registrado." in terminal.output
    assert data.effects("record_case") == []


@pytest.mark.anyio
@pytest.mark.parametrize("reply", ["não", "", "yes", "simmm"])
async def test_anything_but_yes_discards_the_cancel(graph: CaseGraph, deps: Deps, data: FakeData, reply: str) -> None:
    terminal = await talk(graph, deps, "Ela quer cancelar", reply)

    # A fala e as fontes da proposta já estavam na tela: a resposta traz só o desfecho.
    assert terminal.lines[-1] == f"Aviso: {REJECTED_NOTICE}"
    assert data.effects("cancel_held_payment") == []


@pytest.mark.anyio
async def test_close_records_the_case_and_leaves_only_navigation(
    graph: CaseGraph, deps: Deps, data: FakeData, classifier: FakeClassifier
) -> None:
    terminal = await talk(graph, deps, "/encerrar", "1", "Cliente vai aguardar a análise.", "sim", "Ela quer cancelar")

    assert "desfecho pagamento mantido" in terminal.output
    assert "Atendimento encerrado." in terminal.output
    assert data.effects("record_case")[0]["outcome"] == "payment_kept"
    assert data.cases[CASE]["for_manager"]["status"] == "closed"
    # A fala depois do encerramento não vira rodada.
    assert terminal.lines[-1] == CLOSED_NOTICE
    assert "Ela quer cancelar" not in classifier.seen


@pytest.mark.anyio
@pytest.mark.parametrize(("resolution", "notes"), [("9", "Notas."), ("1", "   ")])
async def test_bad_close_input_records_nothing(
    graph: CaseGraph, deps: Deps, data: FakeData, resolution: str, notes: str
) -> None:
    terminal = await talk(graph, deps, "/encerrar", resolution, notes, "/sair")

    assert "Nada foi registrado." in terminal.output
    assert data.effects("record_case") == []


@pytest.mark.anyio
async def test_a_closed_case_opens_read_only(graph: CaseGraph, deps: Deps, data: FakeData) -> None:
    data.cases[CASE]["for_manager"]["status"] = "closed"

    terminal = await talk(graph, deps, "Ela quer cancelar", "sim")

    assert "já está encerrado" in terminal.output
    assert terminal.lines[-2:] == [CLOSED_NOTICE, CLOSED_NOTICE]
    assert data.effects("cancel_held_payment") == []


@pytest.mark.anyio
async def test_cases_lists_the_queue_and_marks_the_open_one(graph: CaseGraph, deps: Deps, data: FakeData) -> None:
    data.add_second_case()

    terminal = await talk(graph, deps, "/casos", "/sair")

    queue = terminal.lines[-1].splitlines()
    assert queue[1].startswith("  case_01  Helena Duarte, R$ 3.500,00")
    assert queue[1].endswith("aberto  ← atual")
    assert queue[2].startswith("  case_03  Marina Costa, R$ 4.200,00")


@pytest.mark.anyio
async def test_switching_case_opens_the_other_and_keeps_the_first(graph: CaseGraph, deps: Deps, data: FakeData) -> None:
    data.add_second_case()

    terminal = await talk(graph, deps, "Ela quer cancelar", "não", "/caso case_03", "Ela quer cancelar", "sim", "/sair")

    assert "Marina Costa" in terminal.output
    # A proposta recusada fica no case_01, e o cancelamento aprovado vai ao caso aberto.
    assert [e["payment_id"] for e in data.effects("cancel_held_payment")] == ["pay_05"]
    assert data.payments["pay_01"]["for_manager"]["status"] == "held"
    first = await graph.aget_state(thread_config(CASE))
    assert first.values["handoff"].id == CASE


@pytest.mark.anyio
async def test_a_closed_case_still_lets_the_manager_switch(graph: CaseGraph, deps: Deps, data: FakeData) -> None:
    data.add_second_case()

    terminal = await talk(
        graph, deps, "/encerrar", "1", "Cliente vai aguardar.", "sim", "/caso case_03", "/fatos", "/sair"
    )

    assert data.cases[CASE]["for_manager"]["status"] == "closed"
    assert "Marina Costa" in terminal.lines[-1]
    assert CLOSED_NOTICE not in terminal.lines[-1]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("/caso case_99", "Não achamos o caso case_99 na sua carteira. Você continua no caso case_01."),
        ("/caso 03", "Informe o caso assim: /caso case_03. A fila está em /casos."),
        ("/caso", "Informe o caso assim: /caso case_03. A fila está em /casos."),
        ("/caso case_01", "O caso case_01 já está aberto."),
    ],
)
async def test_a_case_that_does_not_open_keeps_the_current_one(
    graph: CaseGraph, deps: Deps, command: str, message: str
) -> None:
    terminal = await talk(graph, deps, command, "/fatos", "/sair")

    assert message in terminal.lines
    assert "Helena Duarte" in terminal.lines[-1]


@pytest.mark.anyio
@pytest.mark.parametrize("line", ["Ela quer cancelar", "/fatos"])
async def test_a_case_closed_on_the_screen_locks_the_cli(
    graph: CaseGraph, deps: Deps, data: FakeData, classifier: FakeClassifier, line: str
) -> None:
    def close_on_the_screen() -> str:
        data.cases[CASE]["for_manager"]["status"] = "closed"
        return line

    terminal = await talk(graph, deps, close_on_the_screen, "Ela quer cancelar", "/sair")

    assert "Este atendimento já está encerrado." in terminal.output
    assert terminal.lines[-1] == CLOSED_NOTICE
    assert classifier.seen == []
    assert data.effects("cancel_held_payment") == []


@pytest.mark.anyio
async def test_reopening_asks_the_pending_approval_first(graph: CaseGraph, deps: Deps, data: FakeData) -> None:
    config = thread_config(CASE)
    await graph.ainvoke(round_input(CASE), config, context=deps)
    await graph.ainvoke(round_input(CASE, "Ela quer cancelar"), config, context=deps)

    terminal = await talk(graph, deps, "sim", "/sair")

    assert terminal.lines[0] == "Este atendimento tem uma ação esperando a sua aprovação."
    assert "Transação cancelada." in terminal.output
    assert len(data.effects("cancel_held_payment")) == 1


@pytest.mark.anyio
async def test_reopening_shows_nothing_to_another_manager(graph: CaseGraph, deps: Deps, data: FakeData) -> None:
    config = thread_config(CASE)
    await graph.ainvoke(round_input(CASE), config, context=deps)
    await graph.ainvoke(round_input(CASE, "Ela quer cancelar"), config, context=deps)
    # Outro gerente no mesmo case_id: o servidor não acha nada na carteira dele.
    data.cases.clear()
    data.customers.clear()
    data.payments.clear()

    terminal = Terminal(["sim", "/sair"])
    with pytest.raises(NotFoundError):
        await Session(graph, deps, CASE, terminal.ask, terminal.show).run()

    assert terminal.lines == []
    assert data.effects("cancel_held_payment") == []


@pytest.mark.anyio
async def test_a_dropped_action_blocks_new_rounds_until_retried(graph: CaseGraph, data: FakeData) -> None:
    async with Client(build_server(data), cache=None) as client:
        deps = Deps(
            bank=LostResponseBank(client),
            classifier=FakeClassifier({"Ela quer cancelar": "cancel_request"}),
            model=FakeLanguageModel(),
        )
        terminal = await talk(graph, deps, "Ela quer cancelar", "sim", "Quando o dinheiro cai?", "/retomar", "/sair")

    assert "erro: conexão caiu" in terminal.output
    assert terminal.lines.count(STALLED_NOTICE) == 2
    assert "Transação cancelada. (Resultado de uma tentativa anterior" in terminal.output
    keys = {c["idempotency_key"] for c in data.effects("cancel_held_payment")}
    assert len(keys) == 1


@pytest.mark.anyio
async def test_reopening_keeps_a_dropped_action_until_retried(graph: CaseGraph, data: FakeData) -> None:
    async with Client(build_server(data), cache=None) as client:
        deps = Deps(
            bank=LostResponseBank(client),
            classifier=FakeClassifier({"Ela quer cancelar": "cancel_request"}),
            model=FakeLanguageModel(),
        )
        await talk(graph, deps, "Ela quer cancelar", "sim", "/sair")

        terminal = await talk(graph, deps, "/retomar", "/sair")

    facts, notice = terminal.lines[:2]
    assert facts.startswith(f"Atendimento {CASE}")
    assert notice == STALLED_NOTICE
    assert "Transação cancelada. (Resultado de uma tentativa anterior" in terminal.output
    keys = {c["idempotency_key"] for c in data.effects("cancel_held_payment")}
    assert len(keys) == 1


class FlakyHandoffBank(BankClient):
    """A primeira leitura do handoff falha, como o servidor fora do ar."""

    def __init__(self, client: Client) -> None:
        super().__init__(client)
        self.failed = False

    async def get_handoff(self, case_id: CaseID) -> Handoff:
        if not self.failed:
            self.failed = True
            raise UnavailableError("servidor fora do ar")
        return await super().get_handoff(case_id)


@pytest.mark.anyio
async def test_a_round_dropped_before_the_action_is_not_a_stalled_action(
    graph: CaseGraph, deps: Deps, data: FakeData
) -> None:
    async with Client(build_server(data), cache=None) as client:
        flaky = Deps(bank=FlakyHandoffBank(client), classifier=deps.classifier, model=deps.model)
        with pytest.raises(UnavailableError):
            await graph.ainvoke(round_input(CASE), thread_config(CASE), context=flaky)

        terminal = await talk(graph, flaky, "/retomar", "/sair")

    assert STALLED_NOTICE not in terminal.lines
    assert "Pode ser dito à cliente:" in terminal.output
    assert "Não há ação para retomar." in terminal.lines


@pytest.mark.anyio
async def test_resume_is_always_a_bool(graph: CaseGraph, deps: Deps, monkeypatch: pytest.MonkeyPatch) -> None:
    resumes: list[object] = []
    original = graph.ainvoke

    async def spy(graph_input: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(graph_input, Command):
            resumes.append(graph_input.resume)
        return await original(graph_input, *args, **kwargs)

    monkeypatch.setattr(graph, "ainvoke", spy)
    await talk(graph, deps, "Ela quer cancelar")

    assert resumes == [False]


def test_missing_token_exits_with_a_message(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("MCP_TOKEN", raising=False)

    assert main(["case_01"]) == 1
    assert "MCP_TOKEN" in capsys.readouterr().err


def test_langsmith_tracing_on_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MCP_TOKEN", "tok")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")

    assert main(["case_01"]) == 1
    assert "LANGSMITH_TRACING" in capsys.readouterr().err


@pytest.mark.anyio
async def test_read_line_drops_bytes_that_are_not_utf8(monkeypatch: pytest.MonkeyPatch) -> None:
    # Metade de um acento apagado pela metade no TTY do Docker: o surrogate
    # que sobrava derrubava o JSON da chamada ao modelo.
    stdin = io.TextIOWrapper(io.BytesIO(b"servi\xc2\xc3\xa7o\n"), encoding="utf-8", errors="surrogateescape")
    monkeypatch.setattr("sys.stdin", stdin)

    line = await read_line("> ")

    assert line == "serviço"
    line.encode("utf-8")
