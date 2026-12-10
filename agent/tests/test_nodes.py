import pytest

from assistant import nodes
from assistant.contract import (
    CancelResult,
    ForCustomer,
    ForManager,
    Guidance,
    GuidanceForCustomer,
    PaymentForCustomer,
    RecordResult,
)
from assistant.llm import Intent
from assistant.nodes import Deps, GraphStateError
from assistant.prompts import ANSWER_PROMPT_VERSION
from assistant.state import CancelProposal, CaseState, CloseRequest, RecordProposal, new_idempotency_key
from tests.fake_server import FakeData
from tests.fakes import FakeClassifier, FakeLanguageModel


async def loaded(deps: Deps, utterance: str | None = None) -> CaseState:
    state: CaseState = {"case_id": "case_01", "utterance": utterance}
    state.update(await nodes.load_case(state, deps))
    return state


def test_start_round_clears_the_previous_output() -> None:
    update = nodes.start_round({"case_id": "case_01", "notice": "velho", "intent": "other"})

    assert update == {
        "intent": None,
        "reply": None,
        "notice": None,
        "proposal": None,
        "approved": None,
        "result": None,
        "looked_up": (),
        "guidance": (),
        "status_change": None,
    }


@pytest.mark.anyio
async def test_load_case_reads_the_customer_once_and_the_case_and_payment_every_round(
    deps: Deps, data: FakeData
) -> None:
    state = await loaded(deps)
    data.payments["pay_01"]["for_manager"] = {"status": "released"}
    # Encerrado na outra interface, entre uma rodada e outra.
    data.cases["case_01"]["for_manager"]["status"] = "closed"

    second = await nodes.load_case(state, deps)

    assert set(second) == {"handoff", "payment", "status_change"}
    assert second["handoff"].for_manager.status == "closed"
    assert second["payment"].for_manager.status == "released"
    assert [name for name, _ in data.calls] == [
        "get_handoff",
        "get_customer",
        "get_payment",
        "get_handoff",
        "get_payment",
    ]


@pytest.mark.anyio
async def test_load_case_warns_when_the_payment_changed_since_the_last_round(deps: Deps, data: FakeData) -> None:
    state = await loaded(deps)
    assert "status_change" not in state

    data.payments["pay_01"]["for_manager"] = {"status": "released"}
    update = await nodes.load_case(state, deps)

    assert update["status_change"] == nodes.STATUS_CHANGE_NOTICE.format(before="retida", now="liberada")
    state.update(update)
    assert "status_change" not in await nodes.load_case(state, deps)


@pytest.mark.anyio
async def test_classify_returns_the_intent(deps: Deps) -> None:
    update = await nodes.classify(await loaded(deps, utterance="Quando o dinheiro cai?"), deps)

    assert update == {"intent": "deadline_question"}


@pytest.mark.anyio
async def test_classifier_down_becomes_a_notice(deps: Deps, classifier: FakeClassifier) -> None:
    classifier.down = True

    update = await nodes.classify(await loaded(deps, utterance="Quando o dinheiro cai?"), deps)

    assert "intent" not in update
    assert update["notice"] == nodes.CLASSIFIER_DOWN_NOTICE


@pytest.mark.anyio
async def test_classify_without_an_utterance_is_a_graph_error(deps: Deps) -> None:
    with pytest.raises(GraphStateError):
        await nodes.classify({"utterance": ""}, deps)


@pytest.mark.anyio
async def test_draft_reply_sends_only_customer_sections(deps: Deps, model: FakeLanguageModel) -> None:
    state = await loaded(deps, utterance="Quando o dinheiro cai?")

    update = await nodes.draft_reply(state, deps)

    assert update["reply"] is not None
    assert update["reply"].source == "llm"
    (utterance, facts) = model.seen[0]
    assert utterance == "Quando o dinheiro cai?"
    assert len(facts) == 3
    assert all(isinstance(f, ForCustomer) and not isinstance(f, ForManager) for f in facts)


@pytest.mark.anyio
async def test_answer_question_reads_only_the_case_customer(
    deps: Deps, data: FakeData, model: FakeLanguageModel
) -> None:
    model.lookups = [5]
    state = await loaded(deps, utterance="E o PIX do mercado?")

    update = await nodes.answer_question(state, deps)

    assert data.calls[-1] == ("list_recent_payments", {"customer_id": "cus_01", "limit": 5})
    # O modelo recebe só a seção da cliente; o estado guarda o pagamento inteiro.
    assert all(type(p) is PaymentForCustomer for p in model.looked_up)
    assert [p.id for p in update["looked_up"]] == ["pay_01", "pay_02"]
    assert update["reply"] is not None
    assert update["reply"].prompt_version == ANSWER_PROMPT_VERSION
    (_, facts) = model.seen[0]
    assert all(isinstance(f, ForCustomer) and not isinstance(f, ForManager) for f in facts)


@pytest.mark.anyio
@pytest.mark.parametrize("intent", list(nodes.GUIDANCE_QUERIES))
async def test_fetch_guidance_runs_the_fixed_query_of_the_intent(deps: Deps, data: FakeData, intent: Intent) -> None:
    update = await nodes.fetch_guidance({"intent": intent}, deps)

    assert data.calls[-1] == ("search_guidance", {"query": nodes.GUIDANCE_QUERIES[intent], "limit": 5})
    assert len(update["guidance"]) == 1


@pytest.mark.anyio
async def test_draft_reply_gets_the_customer_passages_and_drops_the_markers(
    deps: Deps, model: FakeLanguageModel
) -> None:
    state = await loaded(deps, utterance="Quando o dinheiro cai?")
    state.update(await nodes.fetch_guidance({"intent": "deadline_question"}, deps))
    model.reply = "A análise termina em até 72 horas [gdn_prz01]."

    update = await nodes.draft_reply(state, deps)

    (_, facts) = model.seen[0]
    guidance = [f for f in facts if isinstance(f, GuidanceForCustomer)]
    assert [p.id for g in guidance for p in g.passages] == ["gdn_prz01"]
    assert update["reply"] is not None
    assert update["reply"].text == "A análise termina em até 72 horas."
    assert update["reply"].citations == ("gdn_prz01",)


@pytest.mark.anyio
async def test_answer_question_keeps_what_the_search_returned(deps: Deps, model: FakeLanguageModel) -> None:
    model.searches = ["devolução golpe"]
    state = await loaded(deps, utterance="Ela caiu num golpe antes?")

    update = await nodes.answer_question(state, deps)

    # O modelo vê só a seção da cliente; o estado guarda as duas.
    assert all(type(g) is GuidanceForCustomer for g in model.found)
    assert [type(g) for g in update["guidance"]] == [Guidance]
    assert "notice" not in update


@pytest.mark.anyio
async def test_a_search_with_nothing_found_is_told_to_the_manager(deps: Deps, model: FakeLanguageModel) -> None:
    model.searches = ["cheque especial"]
    state = await loaded(deps, utterance="E o cheque especial?")

    update = await nodes.answer_question(state, deps)

    assert update["notice"] == nodes.GUIDANCE_NOT_FOUND_NOTICE
    assert update["reply"] is not None


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        pytest.param(
            "A análise leva até 72 horas [gdn_prz02].", "citação fora dos trechos da cliente: gdn_prz02", id="manager"
        ),
        pytest.param(
            "A análise leva até 72 horas [gdn_xyz99].", "citação fora dos trechos da cliente: gdn_xyz99", id="invented"
        ),
        pytest.param("A análise leva até 72 horas, gdn_prz01.", "id de trecho no texto da fala", id="stray"),
    ],
)
async def test_check_reply_refuses_a_bad_citation(
    deps: Deps, model: FakeLanguageModel, reply: str, reason: str
) -> None:
    state = await loaded(deps, utterance="Quando o dinheiro cai?")
    state.update(await nodes.fetch_guidance({"intent": "deadline_question"}, deps))
    model.reply = reply
    state.update(await nodes.draft_reply(state, deps))

    update = nodes.check_reply(state)

    assert update["reply"] is not None
    assert update["reply"].source == "fixed"
    assert update["notice"] is not None
    assert reason in update["notice"]


@pytest.mark.anyio
async def test_check_reply_accepts_a_customer_citation(deps: Deps, model: FakeLanguageModel) -> None:
    state = await loaded(deps, utterance="Quando o dinheiro cai?")
    state.update(await nodes.fetch_guidance({"intent": "deadline_question"}, deps))
    model.reply = "A análise termina em até 72 horas [gdn_prz01]."
    state.update(await nodes.draft_reply(state, deps))

    assert nodes.check_reply(state) == {}


@pytest.mark.anyio
async def test_check_reply_catches_a_manager_passage_copied_into_the_reply(
    deps: Deps, data: FakeData, model: FakeLanguageModel
) -> None:
    state = await loaded(deps, utterance="Quando o dinheiro cai?")
    state.update(await nodes.fetch_guidance({"intent": "deadline_question"}, deps))
    manager_text = next(p["text"] for p in data.guidance if p["id"] == "gdn_prz02")
    model.reply = manager_text
    state.update(await nodes.draft_reply(state, deps))

    update = nodes.check_reply(state)

    assert update["reply"] is not None
    assert update["reply"].source == "fixed"


@pytest.mark.anyio
async def test_answer_question_with_the_model_down_is_a_notice(deps: Deps, model: FakeLanguageModel) -> None:
    model.down = True
    state = await loaded(deps, utterance="E o PIX do mercado?")

    update = await nodes.answer_question(state, deps)

    assert "reply" not in update
    assert update["notice"] == nodes.REPLY_DOWN_NOTICE


@pytest.mark.anyio
async def test_model_down_leaves_no_reply_and_a_notice(deps: Deps, model: FakeLanguageModel) -> None:
    model.down = True
    state = await loaded(deps, utterance="Quando o dinheiro cai?")

    update = await nodes.draft_reply(state, deps)

    assert "reply" not in update
    assert update["notice"] == nodes.REPLY_DOWN_NOTICE


def test_third_party_reply_is_fixed_text() -> None:
    update = nodes.third_party_reply({})

    assert update["reply"] is not None
    assert update["reply"].source == "fixed"
    assert update["reply"].text == nodes.THIRD_PARTY_REPLY


@pytest.mark.anyio
async def test_propose_cancel_on_a_held_payment(deps: Deps, data: FakeData) -> None:
    state = await loaded(deps)

    first, second = nodes.propose_cancel(state), nodes.propose_cancel(state)

    assert isinstance(first["proposal"], CancelProposal)
    assert isinstance(second["proposal"], CancelProposal)
    assert first["proposal"].payment_id == "pay_01"
    assert first["proposal"].idempotency_key != second["proposal"].idempotency_key
    assert first["reply"] is not None
    assert first["reply"].text == nodes.SAFETY_GUIDANCE
    assert data.effects("cancel_held_payment") == []


@pytest.mark.anyio
async def test_propose_cancel_when_no_longer_held(deps: Deps, data: FakeData) -> None:
    data.payments["pay_01"]["for_manager"] = {"status": "released"}
    state = await loaded(deps)

    update = nodes.propose_cancel(state)

    assert "proposal" not in update
    assert update["notice"] is not None
    assert "liberada" in update["notice"]


def test_propose_record_takes_the_close_request() -> None:
    close = CloseRequest(resolution="payment_kept", notes="Cliente vai aguardar a análise.")

    update = nodes.propose_record({"close": close})

    assert isinstance(update["proposal"], RecordProposal)
    assert (update["proposal"].resolution, update["proposal"].notes) == ("payment_kept", close.notes)


@pytest.mark.anyio
@pytest.mark.parametrize("approved", [None, False])
async def test_act_without_approval_does_nothing(deps: Deps, data: FakeData, approved: bool | None) -> None:
    proposal = CancelProposal(payment_id="pay_01", idempotency_key=new_idempotency_key())

    with pytest.raises(GraphStateError):
        await nodes.act({"case_id": "case_01", "proposal": proposal, "approved": approved}, deps)

    assert data.effects("cancel_held_payment") == []


@pytest.mark.anyio
async def test_act_run_twice_cancels_once(deps: Deps, data: FakeData) -> None:
    proposal = CancelProposal(payment_id="pay_01", idempotency_key=new_idempotency_key())
    state: CaseState = {"case_id": "case_01", "proposal": proposal, "approved": True}

    first = await nodes.act(state, deps)
    again = await nodes.act(state, deps)

    assert first["result"] == CancelResult(outcome="cancelled", current_status="cancelled", replayed=False)
    assert again["result"] is not None
    assert again["result"].replayed
    keys = {call["idempotency_key"] for call in data.effects("cancel_held_payment")}
    assert keys == {str(proposal.idempotency_key)}
    assert data.payments["pay_01"]["for_manager"]["status"] == "cancelled"


@pytest.mark.anyio
async def test_act_records_the_case(deps: Deps, data: FakeData) -> None:
    proposal = RecordProposal(
        resolution="payment_kept", notes="Cliente vai aguardar.", idempotency_key=new_idempotency_key()
    )

    update = await nodes.act({"case_id": "case_01", "proposal": proposal, "approved": True}, deps)

    assert update["result"] == RecordResult(outcome="recorded", replayed=False)
    assert data.cases["case_01"]["for_manager"]["status"] == "closed"


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (CancelResult(outcome="cancelled", current_status="cancelled", replayed=False), "Transação cancelada."),
        (CancelResult(outcome="not_held", current_status="released", replayed=False), "está liberada"),
        (CancelResult(outcome="over_limit", current_status="held", replayed=False), "alçada"),
        (CancelResult(outcome="case_closed", current_status="held", replayed=False), "encerrado"),
        (CancelResult(outcome="not_in_case", current_status="held", replayed=False), "não é a deste"),
        (RecordResult(outcome="recorded", replayed=False), "registrado"),
        (RecordResult(outcome="case_closed", replayed=False), "encerrado"),
        (RecordResult(outcome="recorded", replayed=True), "tentativa anterior"),
    ],
)
def test_every_outcome_has_words_for_the_manager(result: CancelResult | RecordResult, expected: str) -> None:
    assert expected in nodes.result_notice(result)
