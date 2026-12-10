"""A tela do gerente com o AppTest do Streamlit, contra o servidor fake e os LLMs falsos.

Cada ação da tela abre conexões novas num event loop novo, como no
navegador: o connect de mentira abre um cliente MCP por ação, sobre o mesmo
banco fake e o mesmo checkpoint em memória.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from mcp import Client
from streamlit.testing.v1 import AppTest

from assistant import ui
from assistant.attendance import Attendance, LastReply
from assistant.bank import BankClient, UnavailableError
from assistant.cli import STALLED_NOTICE
from assistant.contract import CaseID, CaseList
from assistant.graph import build_graph
from assistant.nodes import REJECTED_NOTICE, Deps
from assistant.state import checkpoint_serializer
from tests.fake_server import FakeData, build_server
from tests.fakes import FakeClassifier, FakeLanguageModel, LostResponseBank

SCRIPT = Path(__file__).parent.parent / "streamlit_app.py"
MANAGER_ONLY = "Alertas registrados na conta de destino"


@pytest.fixture
def lost_response() -> list[bool]:
    """Ligado, o banco cancela e a resposta se perde, uma vez."""
    return []


@pytest.fixture
def app(
    monkeypatch: pytest.MonkeyPatch,
    data: FakeData,
    classifier: FakeClassifier,
    model: FakeLanguageModel,
    lost_response: list[bool],
) -> AppTest:
    graph = build_graph(InMemorySaver(serde=checkpoint_serializer()))
    # Cada ação abre um banco novo: quem lembra que a resposta já se perdeu é o teste.
    already_lost: list[bool] = []

    @asynccontextmanager
    async def connect(case_id: CaseID, last_reply: LastReply | None) -> AsyncIterator[Attendance]:
        async with Client(build_server(data), cache=None) as client:
            bank = BankClient(client)
            if lost_response:
                bank = LostResponseBank(client)
                bank.lost = bool(already_lost)
            yield Attendance(graph, Deps(bank=bank, classifier=classifier, model=model), case_id, last_reply)
            if isinstance(bank, LostResponseBank) and bank.lost:
                already_lost.append(True)

    async def fetch_queue() -> CaseList:
        async with Client(build_server(data), cache=None) as client:
            return await BankClient(client).list_cases()

    monkeypatch.setattr(ui, "connect", connect)
    monkeypatch.setattr(ui, "fetch_queue", fetch_queue)
    monkeypatch.setenv("UI_CASE", "case_01")
    return AppTest.from_file(str(SCRIPT), default_timeout=10)


def text_of(block: object) -> str:
    """Todo o texto de markdown, avisos e legendas de um bloco da tela."""
    parts: list[str] = []
    for kind in ("markdown", "caption", "info", "warning", "error", "success"):
        parts += [str(e.value) for e in getattr(block, kind)]
    return "\n".join(parts)


def column(app: AppTest, heading: str) -> object:
    """A coluna da tela com este subtítulo: as citações abrem colunas dentro dela, e os índices mudam."""
    return next(c for c in app.columns if heading in [h.value for h in c.subheader])


def heard(app: AppTest) -> object:
    return column(app, "O que a cliente já ouviu")


def say(app: AppTest) -> object:
    return column(app, "O que você pode dizer")


def mine(app: AppTest) -> object:
    return column(app, "Só para você")


def unescape(text: str) -> str:
    return text.replace("\\", "")


def test_opening_shows_the_facts_by_audience(app: AppTest) -> None:
    app.run()

    assert not app.exception
    left, center, right = heard(app), say(app), mine(app)
    assert "Teme ter perdido o dinheiro" in text_of(left)
    assert MANAGER_ONLY in text_of(right)
    assert MANAGER_ONLY not in text_of(left) + text_of(center)
    assert "Em análise" in text_of(app.columns[4])


def test_a_question_gets_a_reply_card_without_manager_facts(app: AppTest, model: FakeLanguageModel) -> None:
    model.reply = "A análise termina em até 72 horas [gdn_prz01]."
    app.run()

    app.chat_input[0].set_value("Quando o dinheiro cai?").run()

    assert not app.exception
    center, right = say(app), mine(app)
    shown = unescape(text_of(center))
    assert "A análise termina em até 72 horas." in shown
    assert "Passou no verificador de vazamento" in shown
    # O briefing do gerente fica na coluna dele, nunca no cartão da fala.
    assert "O gerente não antecipa a análise" in text_of(right)
    assert "O gerente não antecipa a análise" not in shown
    assert MANAGER_ONLY not in shown


def test_approving_a_cancel_runs_it_once(app: AppTest, data: FakeData) -> None:
    app.run()
    app.chat_input[0].set_value("Ela quer cancelar").run()

    assert app.chat_input[0].disabled
    assert "Proposta: cancelar o PIX" in unescape(text_of(say(app)))

    app.button(key="approve").click().run()

    assert not app.exception
    assert "Transação cancelada." in text_of(say(app))
    assert len(data.effects("cancel_held_payment")) == 1
    assert not app.chat_input[0].disabled
    # O selo acompanha o cancelamento, sem o aviso de mudança: quem mudou foi o gerente.
    assert "Cancelada" in text_of(app.columns[4])
    assert not app.warning
    # A sugestão de encerrar: o formulário aberto, com o desfecho marcado.
    assert [m.value for m in app.success] == [ui.CLOSE_AFTER_CANCEL_MESSAGE]
    close = next(e for e in app.expander if e.label == "Encerrar o atendimento")
    assert close.proto.expanded
    assert app.selectbox[0].value == "2"


def test_refusing_a_cancel_changes_nothing(app: AppTest, data: FakeData) -> None:
    app.run()
    app.chat_input[0].set_value("Ela quer cancelar").run()

    app.button(key="refuse").click().run()

    assert REJECTED_NOTICE in text_of(say(app))
    assert data.effects("cancel_held_payment") == []


def test_feedback_is_once_per_reply(app: AppTest) -> None:
    app.run()
    app.chat_input[0].set_value("Quando o dinheiro cai?").run()

    app.button(key="useful").click().run()

    assert [s.value for s in app.success] == [
        "Avaliação registrada. A telemetria está desligada: a avaliação não foi enviada."
    ]
    assert not [b for b in app.button if b.key in ("useful", "not_useful")]


@pytest.mark.parametrize("lost_response", [[True]])
def test_a_dropped_action_blocks_the_screen_until_resumed(app: AppTest, data: FakeData) -> None:
    app.run()
    app.chat_input[0].set_value("Ela quer cancelar").run()

    app.button(key="approve").click().run()

    assert "conexão caiu" in text_of(app)
    assert STALLED_NOTICE in text_of(say(app))
    assert app.chat_input[0].disabled

    next(b for b in app.button if b.label == "Retomar a ação").click().run()

    assert not app.chat_input[0].disabled
    assert len({c["idempotency_key"] for c in data.effects("cancel_held_payment")}) == 1


def test_close_needs_approval_and_locks_the_screen(app: AppTest, data: FakeData) -> None:
    app.run()
    app.text_area[0].set_value("Cliente vai aguardar a análise.")
    app.button[-1].click().run()

    assert "encerrar o atendimento com o desfecho pagamento mantido" in unescape(text_of(say(app)))

    app.button(key="approve").click().run()

    assert "Atendimento encerrado." in text_of(say(app))
    assert app.chat_input[0].disabled
    assert data.cases["case_01"]["for_manager"]["status"] == "closed"


def test_a_bank_error_is_a_message_not_a_stack_trace(app: AppTest, monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def down(case_id: CaseID, last_reply: LastReply | None) -> AsyncIterator[Attendance]:
        raise UnavailableError("servidor fora do ar")
        yield  # pragma: no cover

    monkeypatch.setattr(ui, "connect", down)

    app.run()

    assert not app.exception
    assert [e.value for e in app.error] == ["servidor fora do ar"]


def test_a_new_session_picks_up_the_pending_proposal(app: AppTest, data: FakeData) -> None:
    app.run()
    app.chat_input[0].set_value("Ela quer cancelar").run()

    # Recarregar a página abre uma sessão nova do Streamlit: o estado vem do checkpoint.
    reloaded = AppTest.from_file(str(SCRIPT), default_timeout=10)
    reloaded.run()

    assert not reloaded.exception
    assert "Proposta: cancelar o PIX" in unescape(text_of(say(reloaded)))
    assert reloaded.chat_input[0].disabled
    reloaded.button(key="approve").click().run()
    assert len(data.effects("cancel_held_payment")) == 1


def test_a_case_outside_the_portfolio_is_only_a_message(app: AppTest, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UI_CASE", "case_99")

    app.run()

    assert not app.exception
    assert [e.value for e in app.error] == [
        "Não achamos o atendimento case_99 na sua carteira. Confira o número do caso."
    ]
    assert not app.subheader


@pytest.mark.parametrize("utterance", [None, "Ela quer cancelar"], ids=["idle", "pending_proposal"])
def test_another_manager_never_sees_the_checkpoint(app: AppTest, data: FakeData, utterance: str | None) -> None:
    app.run()
    if utterance:
        app.chat_input[0].set_value(utterance).run()

    # O checkpoint é por caso: outro gerente abrindo o mesmo case_id cai no
    # mesmo atendimento gravado. O servidor confere a carteira em toda
    # leitura, e para ele o caso, a cliente e a transação não existem.
    data.cases.clear()
    data.customers.clear()
    data.payments.clear()
    other = AppTest.from_file(str(SCRIPT), default_timeout=10)
    other.run()

    assert not other.exception
    assert [e.value for e in other.error] == [
        "Não achamos o atendimento case_01 na sua carteira. Confira o número do caso."
    ]
    assert not other.subheader
    assert MANAGER_ONLY not in text_of(other)


def test_the_sidebar_lists_the_queue_with_the_open_case_selected(app: AppTest, data: FakeData) -> None:
    data.add_second_case()

    app.run()

    picker = app.sidebar.radio[0]
    assert [unescape(o) for o in picker.options] == [
        "Helena Duarte · R$ 3.500,00  \n:gray[case_01 · 05/12 10:36]",
        "Marina Costa · R$ 4.200,00  \n:gray[case_03 · 05/12 15:00]",
    ]
    assert picker.value == "case_01"


def test_switching_cases_keeps_each_screen(app: AppTest, data: FakeData) -> None:
    data.add_second_case()
    app.run()
    app.chat_input[0].set_value("Ela quer cancelar").run()

    app.sidebar.radio[0].set_value("case_03").run()

    assert not app.exception
    assert app.title[0].value == "Atendimento case_03"
    assert "Marina Costa" in text_of(app)
    assert not app.chat_input[0].disabled

    app.sidebar.radio[0].set_value("case_01").run()

    # A proposta pendente continua no case_01, e a tela dele volta como estava.
    assert app.title[0].value == "Atendimento case_01"
    assert "Proposta: cancelar o PIX" in unescape(text_of(say(app)))
    assert app.chat_input[0].disabled


def test_closing_a_case_shows_it_closed_in_the_queue(app: AppTest, data: FakeData) -> None:
    app.run()
    app.text_area[0].set_value("Cliente vai aguardar.")
    app.button[-1].click().run()
    app.button(key="approve").click().run()

    assert data.cases["case_01"]["for_manager"]["status"] == "closed"
    assert app.sidebar.radio[0].options[0].endswith(":gray-badge[Encerrado]")
    assert app.sidebar.radio[0].value == "case_01"


def test_without_the_queue_the_case_still_opens(app: AppTest, monkeypatch: pytest.MonkeyPatch) -> None:
    async def down() -> CaseList:
        raise UnavailableError("servidor fora do ar")

    monkeypatch.setattr(ui, "fetch_queue", down)

    app.run()

    assert not app.exception
    assert [w.value for w in app.sidebar.warning] == [
        "A fila de casos não carregou: servidor fora do ar. "
        "O caso aberto continua; a fila tenta de novo no próximo clique."
    ]
    assert app.title[0].value == "Atendimento case_01"


def test_a_case_closed_in_the_cli_opens_closed_on_the_screen(app: AppTest, data: FakeData) -> None:
    app.run()
    data.cases["case_01"]["for_manager"]["status"] = "closed"

    # Uma sessão nova da tela, com o checkpoint ainda do caso aberto.
    reloaded = AppTest.from_file(str(SCRIPT), default_timeout=10)
    reloaded.run()

    assert "Atendimento encerrado." in text_of(say(reloaded))
    assert reloaded.chat_input[0].disabled


def test_a_case_closed_elsewhere_locks_the_open_screen(
    app: AppTest, data: FakeData, classifier: FakeClassifier
) -> None:
    app.run()
    data.cases["case_01"]["for_manager"]["status"] = "closed"

    app.chat_input[0].set_value("Ela quer cancelar").run()

    assert "Atendimento encerrado." in text_of(say(app))
    assert app.chat_input[0].disabled
    assert classifier.seen == []
    assert "Ela quer cancelar" not in text_of(say(app))
