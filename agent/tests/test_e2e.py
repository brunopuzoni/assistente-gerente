"""Testes contra o servidor Go de verdade, com o banco do seed.

Conferem o contrato entre as duas linguagens: o que o servidor devolve passa
pelos modelos do agente. Rodam só com E2E_MCP_URL e os tokens dos dois
gerentes do seed no ambiente (make agent-e2e, ou o job da CI).
"""

import os
from uuid import uuid4

import pytest
from pydantic import SecretStr

from assistant.bank import PROTOCOL_VERSION, AuthError, BankClient, NotFoundError, ToolError
from assistant.config import Settings

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif("E2E_MCP_URL" not in os.environ, reason="sem servidor MCP (E2E_MCP_URL)"),
]


def settings(token_env: str) -> Settings:
    return Settings(mcp_url=os.environ["E2E_MCP_URL"], mcp_token=SecretStr(os.environ[token_env]))


async def test_manager_reads_the_seed_case() -> None:
    async with BankClient.connect(settings("E2E_TOKEN_G001")) as bank:
        assert bank.protocol_version == PROTOCOL_VERSION
        handoff = await bank.get_handoff("case_01")
        customer = await bank.get_customer(handoff.for_manager.customer_id)
        payment = await bank.get_payment(handoff.for_manager.payment_id)
        recent = await bank.list_recent_payments(customer.id)

    assert handoff.for_manager.status == "open"
    assert handoff.for_customer.messages
    assert payment.for_manager.status == "held"
    assert payment.for_customer.status_label == "Em análise"
    assert payment.for_customer.review_deadline is not None
    assert payment.for_manager.hold_reason
    assert payment.id in {p.id for p in recent.payments}


@pytest.mark.parametrize(
    ("token_env", "want"),
    [("E2E_TOKEN_G001", ["case_01", "case_03", "case_04"]), ("E2E_TOKEN_G002", ["case_02"])],
)
async def test_each_manager_lists_only_the_own_queue(token_env: str, want: list[str]) -> None:
    async with BankClient.connect(settings(token_env)) as bank:
        queue = await bank.list_cases()

    assert [c.id for c in queue.cases] == want


@pytest.mark.parametrize(
    ("tool", "arg"),
    [("get_handoff", "case_01"), ("get_customer", "cus_01"), ("get_payment", "pay_01")],
)
async def test_other_portfolio_is_not_found(tool: str, arg: str) -> None:
    async with BankClient.connect(settings("E2E_TOKEN_G002")) as bank:
        with pytest.raises(NotFoundError):
            await getattr(bank, tool)(arg)


async def test_not_found_leaves_the_session_unwrapped() -> None:
    with pytest.raises(NotFoundError):
        async with BankClient.connect(settings("E2E_TOKEN_G002")) as bank:
            await bank.get_handoff("case_01")


async def test_invalid_input_is_refused_by_the_server_schema() -> None:
    async with BankClient.connect(settings("E2E_TOKEN_G001")) as bank:
        with pytest.raises(ToolError, match="pattern"):
            await bank.get_payment("xx")


async def test_rejected_token_is_an_auth_error() -> None:
    bad = Settings(mcp_url=os.environ["E2E_MCP_URL"], mcp_token=SecretStr("not-a-jwt"))

    with pytest.raises(AuthError):
        async with BankClient.connect(bad) as bank:
            await bank.get_handoff("case_01")


async def test_cancel_refusal_and_replay_follow_the_contract() -> None:
    # pay_02 é da cliente, mas não é o pagamento do case_01: a recusa passa
    # pelo modelo do agente sem mudar o estado que os outros testes leem.
    key = uuid4()
    async with BankClient.connect(settings("E2E_TOKEN_G001")) as bank:
        first = await bank.cancel_held_payment("case_01", "pay_02", key)
        again = await bank.cancel_held_payment("case_01", "pay_02", key)

    assert (first.outcome, first.current_status, first.replayed) == ("not_in_case", "released", False)
    assert (again.outcome, again.replayed) == ("not_in_case", True)


async def test_guidance_never_returns_a_restricted_passage() -> None:
    # gdn_af03 é o trecho restrito mais próximo desta pergunta na base do seed.
    async with BankClient.connect(settings("E2E_TOKEN_G001")) as bank:
        guidance = await bank.search_guidance("pontuação de corte do modelo de risco", limit=8)
        deadline = await bank.search_guidance("prazo da análise de segurança")

    ids = {p.id for p in (*guidance.for_customer.passages, *guidance.for_manager.passages)}
    assert not any(i.startswith("gdn_af") for i in ids)
    assert deadline.found
    assert "gdn_prz01" in {p.id for p in deadline.for_customer.passages}
