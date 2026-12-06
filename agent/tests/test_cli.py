import pytest

from assistant.bank import BankClient
from assistant.cli import format_brl, format_facts, load_case, main


@pytest.mark.parametrize(
    ("cents", "text"),
    [(0, "R$ 0,00"), (5, "R$ 0,05"), (350000, "R$ 3.500,00"), (123456789, "R$ 1.234.567,89")],
)
def test_format_brl(cents: int, text: str) -> None:
    assert format_brl(cents) == text


@pytest.mark.anyio
async def test_manager_facts_stay_out_of_the_customer_block(bank: BankClient) -> None:
    facts = format_facts(*await load_case(bank, "case_01"))
    customer_block, manager_block = facts.split("Só para o gerente:")

    assert "Em análise" in customer_block
    assert "Alertas registrados na conta de destino" not in customer_block
    assert "Alertas registrados na conta de destino" in manager_block


def test_missing_token_exits_with_a_message(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("MCP_TOKEN", raising=False)

    assert main(["case_01"]) == 1
    assert "MCP_TOKEN" in capsys.readouterr().err
