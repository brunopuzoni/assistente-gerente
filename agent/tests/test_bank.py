import socket
from typing import Any
from uuid import UUID

import httpx2
import pytest
from pydantic import SecretStr

from assistant.bank import (
    BankClient,
    BearerAuth,
    ContractError,
    NotFoundError,
    ToolError,
    UnavailableError,
)
from assistant.config import Settings
from assistant.contract import CancelResult, ForCustomer, ForManager, RecordResult
from tests.fake_server import FakeData


@pytest.mark.anyio
async def test_reads_the_case_and_follows_its_ids(bank: BankClient) -> None:
    handoff = await bank.get_handoff("case_01")
    customer = await bank.get_customer(handoff.for_manager.customer_id)
    payment = await bank.get_payment(handoff.for_manager.payment_id)

    assert len(handoff.for_customer.messages) == 2
    assert customer.for_customer.name == "Helena Duarte"
    assert payment.for_customer.amount_cents == 350000
    assert payment.for_manager.status == "held"
    assert payment.for_customer.review_deadline is not None


@pytest.mark.anyio
async def test_list_cases_reads_the_queue(bank: BankClient, data: FakeData) -> None:
    queue = await bank.list_cases()

    assert [c.id for c in queue.cases] == ["case_01"]
    assert queue.cases[0].for_manager.customer_name == "Helena Duarte"
    assert queue.cases[0].for_manager.amount_cents == 350000
    assert data.calls == [("list_cases", {})]


@pytest.mark.anyio
async def test_sections_are_typed_by_audience(bank: BankClient) -> None:
    payment = await bank.get_payment("pay_01")

    assert isinstance(payment.for_customer, ForCustomer)
    assert not isinstance(payment.for_customer, ForManager)
    assert isinstance(payment.for_manager, ForManager)
    assert not isinstance(payment.for_manager, ForCustomer)


@pytest.mark.anyio
async def test_optional_fields_absent_when_not_held(bank: BankClient) -> None:
    payment = await bank.get_payment("pay_02")

    assert payment.for_customer.review_deadline is None
    assert payment.for_manager.hold_reason is None


@pytest.mark.anyio
async def test_recent_payments_sends_limit_only_when_given(bank: BankClient, data: FakeData) -> None:
    await bank.list_recent_payments("cus_01")
    recent = await bank.list_recent_payments("cus_01", limit=1)

    assert len(recent.payments) == 1
    assert data.calls[0] == ("list_recent_payments", {"customer_id": "cus_01", "limit": 5})
    assert data.calls[1] == ("list_recent_payments", {"customer_id": "cus_01", "limit": 1})


@pytest.mark.anyio
async def test_guidance_splits_passages_by_audience(bank: BankClient, data: FakeData) -> None:
    guidance = await bank.search_guidance("prazo da análise")

    assert guidance.found
    assert isinstance(guidance.for_customer, ForCustomer)
    assert isinstance(guidance.for_manager, ForManager)
    assert [p.id for p in guidance.for_customer.passages] == ["gdn_prz01"]
    assert [(p.id, p.rank) for p in guidance.for_manager.passages] == [("gdn_prz02", 2)]
    assert data.calls[-1] == ("search_guidance", {"query": "prazo da análise", "limit": 5})


@pytest.mark.anyio
async def test_guidance_without_passages_is_a_result(bank: BankClient) -> None:
    guidance = await bank.search_guidance("segunda via do cartão")

    assert not guidance.found
    assert guidance.for_customer.passages == ()
    assert guidance.for_manager.passages == ()


@pytest.mark.anyio
async def test_not_found_is_its_own_error(bank: BankClient) -> None:
    with pytest.raises(NotFoundError):
        await bank.get_handoff("case_99")


@pytest.mark.anyio
async def test_other_tool_errors_keep_the_server_text(bank: BankClient, data: FakeData) -> None:
    data.broken.add("get_payment")

    with pytest.raises(ToolError, match="falha interna"):
        await bank.get_payment("pay_01")


@pytest.mark.parametrize(
    ("path", "value"),
    [
        pytest.param(("for_manager", "destination_alerts"), ["conta aberta há 3 dias"], id="unknown field"),
        pytest.param(("unclassified",), "dado sem seção", id="field outside the sections"),
        pytest.param(("for_customer", "amount_cents"), "350000", id="cents as text"),
        pytest.param(("for_customer", "amount_cents"), -1, id="negative cents"),
        pytest.param(("for_manager", "status"), "frozen", id="status outside the enum"),
        pytest.param(("for_customer", "paid_at"), "2026-12-05T09:36:00", id="datetime without zone"),
    ],
)
@pytest.mark.anyio
async def test_response_outside_the_contract_is_refused(
    bank: BankClient, data: FakeData, path: tuple[str, ...], value: Any
) -> None:
    target = data.payments["pay_01"]
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value

    with pytest.raises(ContractError):
        await bank.get_payment("pay_01")


@pytest.mark.anyio
async def test_missing_required_field_is_refused(bank: BankClient, data: FakeData) -> None:
    del data.customers["cus_01"]["for_customer"]["account_status"]

    with pytest.raises(ContractError):
        await bank.get_customer("cus_01")


def test_bearer_auth_sends_the_token_and_flags_a_401() -> None:
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.headers["Authorization"])
        return httpx2.Response(401)

    auth = BearerAuth(SecretStr("tok"))
    with httpx2.Client(transport=httpx2.MockTransport(handler), auth=auth) as http:
        http.post("http://mcp.test/mcp")

    assert seen == ["Bearer tok"]
    assert auth.rejected


@pytest.mark.anyio
async def test_server_down_is_unavailable() -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    settings = Settings(mcp_url=f"http://127.0.0.1:{port}/mcp", mcp_token=SecretStr("tok"))

    with pytest.raises(UnavailableError):
        async with BankClient.connect(settings) as bank:
            await bank.get_handoff("case_01")


KEY = UUID("7f9c2b1e-5d4a-4c3e-9b8f-1a2b3c4d5e6f")


@pytest.mark.anyio
async def test_cancel_sends_the_key_as_text_and_reads_the_result(bank: BankClient, data: FakeData) -> None:
    result = await bank.cancel_held_payment("case_01", "pay_01", KEY)

    assert result == CancelResult(outcome="cancelled", current_status="cancelled", replayed=False)
    assert data.effects("cancel_held_payment") == [
        {"case_id": "case_01", "payment_id": "pay_01", "idempotency_key": str(KEY)}
    ]


@pytest.mark.anyio
async def test_cancel_refusal_is_a_result_not_an_error(bank: BankClient, data: FakeData) -> None:
    data.payments["pay_01"]["for_manager"] = {"status": "released"}

    result = await bank.cancel_held_payment("case_01", "pay_01", KEY)

    assert result.outcome == "not_held"
    assert result.current_status == "released"


@pytest.mark.anyio
async def test_cancel_repeated_with_the_same_key_replays_the_first_result(bank: BankClient) -> None:
    first = await bank.cancel_held_payment("case_01", "pay_01", KEY)
    again = await bank.cancel_held_payment("case_01", "pay_01", KEY)

    assert first.outcome == again.outcome == "cancelled"
    assert again.replayed


@pytest.mark.anyio
async def test_record_case_closes_the_case(bank: BankClient, data: FakeData) -> None:
    result = await bank.record_case("case_01", "payment_kept", "Cliente decidiu aguardar a análise.", KEY)

    assert result == RecordResult(outcome="recorded", replayed=False)
    assert data.cases["case_01"]["for_manager"]["status"] == "closed"


@pytest.mark.anyio
async def test_effect_on_a_missing_case_is_not_found(bank: BankClient) -> None:
    with pytest.raises(NotFoundError):
        await bank.cancel_held_payment("case_99", "pay_01", KEY)
