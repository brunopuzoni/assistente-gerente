import socket
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr

from assistant.bank import (
    BankClient,
    ContractError,
    NotFoundError,
    ToolError,
    UnavailableError,
    _BearerAuth,  # pyright: ignore[reportPrivateUsage]
)
from assistant.config import Settings
from assistant.contract import ForCustomer, ForManager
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
async def test_not_found_is_its_own_error(bank: BankClient) -> None:
    with pytest.raises(NotFoundError):
        await bank.get_handoff("case_99")


@pytest.mark.anyio
async def test_other_tool_errors_keep_the_server_text(bank: BankClient) -> None:
    with pytest.raises(ToolError, match="falha interna"):
        await bank._call("broken", {}, ForCustomer)  # pyright: ignore[reportPrivateUsage]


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

    auth = _BearerAuth(SecretStr("tok"))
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
