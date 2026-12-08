import pytest

from assistant.formatting import format_brl


@pytest.mark.parametrize(
    ("cents", "text"),
    [(0, "R$ 0,00"), (5, "R$ 0,05"), (350000, "R$ 3.500,00"), (123456789, "R$ 1.234.567,89")],
)
def test_format_brl(cents: int, text: str) -> None:
    assert format_brl(cents) == text
