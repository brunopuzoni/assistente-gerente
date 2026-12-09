from typing import Any

import pytest

from assistant.contract import CancelResult, Customer, Guidance, Handoff, Payment, PaymentForCustomer, RecordResult
from assistant.llm import INTENTS, HandoffSummary, LLMUnavailableError, NoLanguageModel
from assistant.state import (
    CancelProposal,
    CaseState,
    CloseRequest,
    RecordProposal,
    SuggestedReply,
    checkpoint_serializer,
    new_idempotency_key,
    state_models,
)
from tests.fake_server import CUSTOMER, HANDOFF, HELD_PAYMENT
from tests.fakes import FakeLookup


def full_state() -> CaseState:
    return {
        "case_id": "case_01",
        "handoff": Handoff.model_validate(HANDOFF),
        "customer": Customer.model_validate(CUSTOMER),
        "payment": Payment.model_validate(HELD_PAYMENT),
        "utterance": "Ela quer cancelar",
        "close": CloseRequest(resolution="payment_kept", notes="Cliente vai aguardar."),
        "intent": "cancel_request",
        "reply": SuggestedReply(text="Entendo.", source="fixed"),
        "notice": None,
        "proposal": CancelProposal(payment_id="pay_01", idempotency_key=new_idempotency_key()),
        "approved": True,
        "result": CancelResult(outcome="cancelled", current_status="cancelled", replayed=False),
    }


def test_serializer_allows_every_model_in_the_state() -> None:
    assert state_models() == {
        Handoff,
        Customer,
        Payment,
        Guidance,
        HandoffSummary,
        CloseRequest,
        SuggestedReply,
        CancelProposal,
        RecordProposal,
        CancelResult,
        RecordResult,
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param(
            "proposal", RecordProposal(resolution="no_decision", notes="x", idempotency_key=new_idempotency_key())
        ),
        pytest.param("result", RecordResult(outcome="recorded", replayed=True)),
    ],
)
def test_state_survives_the_checkpoint_with_its_types(field: str, value: Any) -> None:
    serde = checkpoint_serializer()
    state: dict[str, Any] = {**full_state(), field: value}

    restored = serde.loads_typed(serde.dumps_typed(state))

    assert restored == state
    for key, original in state.items():
        assert type(restored[key]) is type(original), key


def test_serializer_refuses_types_outside_the_state() -> None:
    class Outsider(SuggestedReply):
        pass

    serde = checkpoint_serializer()
    restored = serde.loads_typed(serde.dumps_typed(Outsider(text="x", source="llm")))

    assert not isinstance(restored, Outsider)


def test_idempotency_keys_are_random_v4() -> None:
    first, second = new_idempotency_key(), new_idempotency_key()

    assert first.version == second.version == 4
    assert first != second


def test_intents_are_the_closed_set() -> None:
    assert set(INTENTS) == {
        "deadline_question",
        "account_question",
        "third_party_question",
        "cancel_request",
        "open_question",
        "other",
    }


@pytest.mark.anyio
async def test_no_model_makes_every_llm_step_unavailable() -> None:
    model = NoLanguageModel()

    with pytest.raises(LLMUnavailableError):
        await model.classify("Quando o dinheiro cai?", PaymentForCustomer.model_validate(HELD_PAYMENT["for_customer"]))
    with pytest.raises(LLMUnavailableError):
        await model.draft_reply("Quando o dinheiro cai?", [])
    with pytest.raises(LLMUnavailableError):
        await model.answer_question("E o PIX de ontem?", [], FakeLookup())
