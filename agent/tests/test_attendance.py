"""As regras do atendimento, sem terminal: o que o CLI e a UI compartilham.

A UI abre um Attendance novo por ação, com conexões novas: os testes que
recriam o objeto entre as rodadas imitam esse uso.
"""

from collections.abc import Awaitable, Callable

import pytest
from mcp import Client

from assistant.attendance import (
    ActionStalledError,
    ApprovalPendingError,
    Attendance,
    LastReply,
    NothingToResumeError,
    Round,
    suggested_resolution,
)
from assistant.bank import NotFoundError, UnavailableError
from assistant.graph import CaseGraph
from assistant.nodes import REJECTED_NOTICE, Deps
from assistant.state import CancelProposal, CloseRequest
from tests.fake_server import FakeData, build_server
from tests.fakes import FakeClassifier, FakeLanguageModel, LostResponseBank

CASE = "case_01"
QUESTION = "Quando o dinheiro cai?"
CANCEL = "Ela quer cancelar"


def attendance(graph: CaseGraph, deps: Deps, last_reply: LastReply | None = None) -> Attendance:
    return Attendance(graph, deps, CASE, last_reply)


@pytest.mark.anyio
async def test_a_proposal_waits_for_the_manager_across_instances(graph: CaseGraph, deps: Deps, data: FakeData) -> None:
    out = await attendance(graph, deps).say(CANCEL)
    assert isinstance(out.proposal, CancelProposal)

    pending = await attendance(graph, deps).pending()

    assert pending.proposal == out.proposal
    assert not pending.stalled
    assert data.effects("cancel_held_payment") == []


NEW_ROUNDS: dict[str, Callable[[Attendance], Awaitable[Round]]] = {
    "open": lambda a: a.open(),
    "say": lambda a: a.say(QUESTION),
    "refresh": lambda a: a.refresh(),
    "close": lambda a: a.close(CloseRequest(resolution="payment_kept", notes="Notas.")),
}


@pytest.mark.anyio
@pytest.mark.parametrize("call", NEW_ROUNDS)
async def test_a_pending_proposal_blocks_new_rounds(graph: CaseGraph, deps: Deps, call: str) -> None:
    await attendance(graph, deps).say(CANCEL)
    session = attendance(graph, deps)

    with pytest.raises(ApprovalPendingError):
        await NEW_ROUNDS[call](session)

    assert (await session.pending()).proposal is not None


@pytest.mark.anyio
async def test_approval_runs_the_action_once_even_if_answered_twice(
    graph: CaseGraph, deps: Deps, data: FakeData
) -> None:
    await attendance(graph, deps).say(CANCEL)

    out = await attendance(graph, deps).answer(approve=True)
    # Um segundo clique, ou um rerun da tela, não acha mais proposta.
    with pytest.raises(NothingToResumeError):
        await attendance(graph, deps).answer(approve=True)

    assert out.proposal is None
    assert out.state.get("notice") == "Transação cancelada."
    assert len(data.effects("cancel_held_payment")) == 1


@pytest.mark.anyio
async def test_the_cancelled_outcome_is_suggested_after_the_cancel_and_after_rereading(
    graph: CaseGraph, deps: Deps
) -> None:
    session = attendance(graph, deps)
    opened = await session.open()
    await session.say(CANCEL)
    cancelled = await session.answer(approve=True)
    reread = await session.refresh()

    assert suggested_resolution(opened.state) is None
    assert suggested_resolution(cancelled.state) == "payment_cancelled"
    assert suggested_resolution(reread.state) == "payment_cancelled"


@pytest.mark.anyio
async def test_refusing_discards_the_action(graph: CaseGraph, deps: Deps, data: FakeData) -> None:
    await attendance(graph, deps).say(CANCEL)

    out = await attendance(graph, deps).answer(approve=False)

    assert out.state.get("notice") == REJECTED_NOTICE
    assert data.effects("cancel_held_payment") == []
    assert (await attendance(graph, deps).pending()).proposal is None


@pytest.mark.anyio
async def test_nothing_to_resume_on_an_idle_case(graph: CaseGraph, deps: Deps) -> None:
    session = attendance(graph, deps)
    await session.open()

    with pytest.raises(NothingToResumeError):
        await session.resume()
    with pytest.raises(NothingToResumeError):
        await session.answer(approve=True)


@pytest.mark.anyio
async def test_a_dropped_action_blocks_new_rounds_until_resumed(graph: CaseGraph, data: FakeData) -> None:
    async with Client(build_server(data), cache=None) as client:
        deps = Deps(
            bank=LostResponseBank(client),
            classifier=FakeClassifier({CANCEL: "cancel_request"}),
            model=FakeLanguageModel(),
        )
        await attendance(graph, deps).say(CANCEL)
        with pytest.raises(UnavailableError):
            await attendance(graph, deps).answer(approve=True)

        session = attendance(graph, deps)
        assert await session.stalled()
        with pytest.raises(ActionStalledError):
            await session.say(QUESTION)
        # Reabrir o caso também é uma rodada nova, e descartaria a ação.
        with pytest.raises(ActionStalledError):
            await session.open()

        out = await session.resume()
        assert not await attendance(graph, deps).stalled()

    assert "Transação cancelada." in (out.state.get("notice") or "")
    assert len({c["idempotency_key"] for c in data.effects("cancel_held_payment")}) == 1


@pytest.mark.anyio
async def test_feedback_follows_the_reply_across_instances(graph: CaseGraph, deps: Deps) -> None:
    first = attendance(graph, deps)
    await first.say(QUESTION)
    assert first.last_reply is not None

    # A UI guarda só o last_reply entre uma ação e outra.
    second = attendance(graph, deps, last_reply=first.last_reply)

    assert second.rate(useful=True) == "telemetry_off"
    assert second.rate(useful=False) == "already_rated"


@pytest.mark.anyio
async def test_feedback_needs_a_reply_in_the_latest_round(graph: CaseGraph, deps: Deps) -> None:
    session = attendance(graph, deps)
    assert session.rate(useful=True) == "no_reply"

    await session.say(QUESTION)
    # Uma fala sem intenção cadastrada no fake vira other e não sugere fala.
    await session.say("Ela vai fechar a conta.")

    assert session.rate(useful=True) == "no_reply"


@pytest.mark.anyio
async def test_closing_ends_the_case_only_after_approval(graph: CaseGraph, deps: Deps) -> None:
    out = await attendance(graph, deps).close(CloseRequest(resolution="payment_kept", notes="Vai aguardar."))
    assert out.proposal is not None
    assert not out.ended

    out = await attendance(graph, deps).answer(approve=True)

    assert out.ended


@pytest.mark.anyio
async def test_a_closed_case_opens_read_only(graph: CaseGraph, deps: Deps, data: FakeData) -> None:
    data.cases[CASE]["for_manager"]["status"] = "closed"

    assert (await attendance(graph, deps).open()).read_only


def outside_the_portfolio(data: FakeData) -> None:
    """Outro gerente: o servidor confere a carteira em toda leitura, e para ele
    o caso, a cliente e a transação não existem."""
    data.cases.clear()
    data.customers.clear()
    data.payments.clear()


CHECKPOINT_READS: dict[str, Callable[[Attendance], Awaitable[object]]] = {
    "pending": lambda a: a.pending(),
    "state": lambda a: a.state(),
    "conversation": lambda a: a.conversation(),
    "answer": lambda a: a.answer(approve=True),
    "resume": lambda a: a.resume(),
}


@pytest.mark.anyio
@pytest.mark.parametrize("call", CHECKPOINT_READS)
async def test_another_manager_never_reads_the_checkpoint(
    graph: CaseGraph, deps: Deps, data: FakeData, call: str
) -> None:
    await attendance(graph, deps).say(CANCEL)
    outside_the_portfolio(data)

    # O checkpoint é por caso: o mesmo case_id cai no atendimento gravado.
    with pytest.raises(NotFoundError):
        await CHECKPOINT_READS[call](attendance(graph, deps))

    assert data.effects("cancel_held_payment") == []
