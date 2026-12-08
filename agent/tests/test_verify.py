import pytest

from assistant import nodes
from assistant.contract import Customer, Handoff, Payment
from assistant.verify import LEAK_TERMS, find_bad_citations, find_leaks, normalize, split_citations
from tests.fake_server import CUSTOMER, HANDOFF, HELD_PAYMENT, RELEASED_PAYMENT

HANDOFF_M = Handoff.model_validate(HANDOFF)
CUSTOMER_M = Customer.model_validate(CUSTOMER)
PAYMENT_M = Payment.model_validate(HELD_PAYMENT)


def leaks(text: str) -> tuple[str, ...]:
    return find_leaks(
        text,
        [HANDOFF_M.for_manager, CUSTOMER_M.for_manager, PAYMENT_M.for_manager],
        [HANDOFF_M.for_customer, CUSTOMER_M.for_customer, PAYMENT_M.for_customer],
    )


def test_normalize_drops_case_accents_and_extra_spaces() -> None:
    assert normalize("  Contestação   SUSPEITA\n") == "contestacao suspeita"


def test_a_reply_with_customer_facts_passes() -> None:
    reply = (
        "Entendo a sua preocupação, Helena. O seu PIX de R$ 3.500,00 para Reformas Silva, "
        "feito em 05/12/2026, está em análise, e a análise termina até 08/12/2026 09:36."
    )

    assert leaks(reply) == ()


@pytest.mark.parametrize(
    "reply",
    [
        "A conta de destino tem alertas.",
        "Há uma SUSPEITA sobre o recebedor.",
        "Pode ser uma transação fraudulenta.",
        "Houve contestações contra quem recebeu.",
        "O caso foi comunicado ao COAF.",
        "Existe uma denúncia em andamento.",
        "A conta do favorecido está sob investigação.",
    ],
)
def test_terms_that_hint_at_the_reason_are_caught(reply: str) -> None:
    assert any(reason.startswith("termo:") for reason in leaks(reply))


def test_a_term_must_start_a_word() -> None:
    # "suspeit" dentro de outra palavra não conta: o radical casa no começo.
    assert leaks("Nada a declarar: um caso insuspeito.") == ()


@pytest.mark.parametrize(
    ("reply", "field"),
    [
        ("Motivo: alertas registrados na conta de destino.", "hold_reason"),
        ("Como cliente do segmento Varejo, você tem prioridade.", "segment"),
        ("Você é nossa cliente desde 10/03/2014.", "customer_since"),
    ],
)
def test_manager_values_are_caught(reply: str, field: str) -> None:
    assert f"dado do gerente: {field}" in leaks(reply)


def test_a_manager_value_that_is_also_a_customer_fact_passes() -> None:
    # O caso foi aberto no mesmo dia do PIX: a data é da cliente também.
    assert HANDOFF_M.for_manager.opened_at.date() == PAYMENT_M.for_customer.paid_at.date()

    assert leaks("O PIX que você fez em 05/12/2026 está em análise.") == ()


@pytest.mark.parametrize(
    "fixed",
    [
        pytest.param(nodes.THIRD_PARTY_REPLY, id="third party"),
        pytest.param(nodes.SAFETY_GUIDANCE, id="safety guidance"),
        pytest.param(nodes.safe_reply(PAYMENT_M), id="safe reply, held"),
        pytest.param(nodes.safe_reply(Payment.model_validate(RELEASED_PAYMENT)), id="safe reply, released"),
    ],
)
def test_the_fixed_replies_pass_the_verifier(fixed: str) -> None:
    assert leaks(fixed) == ()


def test_terms_are_already_normalized() -> None:
    # Um termo com acento ou maiúscula nunca casaria com o texto normalizado.
    assert all(normalize(term) == term for term in LEAK_TERMS)


def test_safe_reply_states_the_payment_facts() -> None:
    text = nodes.safe_reply(PAYMENT_M)

    assert "R$ 3.500,00" in text
    assert "Reformas Silva" in text
    assert "em análise" in text
    assert "08/12/2026 09:36" in text


@pytest.mark.parametrize(
    ("raw", "text", "cited"),
    [
        ("Termina em até 72 horas [gdn_prz01].", "Termina em até 72 horas.", ("gdn_prz01",)),
        ("Termina em até 72 horas. [gdn_prz01]", "Termina em até 72 horas.", ("gdn_prz01",)),
        ("Pode pedir [gdn_med01, gdn_med02] e [gdn_med01].", "Pode pedir e.", ("gdn_med01", "gdn_med02")),
        ("Sem citação.", "Sem citação.", ()),
        # Colchetes que não são citação ficam no texto.
        ("Valor [estimado].", "Valor [estimado].", ()),
    ],
)
def test_split_citations(raw: str, text: str, cited: tuple[str, ...]) -> None:
    assert split_citations(raw) == (text, cited)


def test_a_citation_must_be_a_retrieved_customer_passage() -> None:
    allowed = {"gdn_prz01"}

    assert find_bad_citations("Fala.", ("gdn_prz01",), allowed) == ()
    assert find_bad_citations("Fala.", ("gdn_prz02",), allowed) == ("citação fora dos trechos da cliente: gdn_prz02",)


def test_an_id_left_in_the_text_is_refused() -> None:
    # Um marcador malformado deixaria o id na fala, para ser lido à cliente.
    assert find_bad_citations("Termina em 72 horas [gdn_prz01.", (), {"gdn_prz01"}) == (
        "id de trecho no texto da fala",
    )
