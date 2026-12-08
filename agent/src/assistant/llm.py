"""As etapas do atendimento que usam um LLM, atrás de interfaces (ADR 0006).

O grafo depende só destes protocolos. A implementação com a API da Anthropic
e os fakes dos testes são intercambiáveis, e trocar de modelo ou de provedor
não muda o grafo.
"""

from collections.abc import Sequence
from typing import Literal, Protocol, get_args

from assistant.contract import ForCustomer, GuidanceForCustomer, PaymentForCustomer

type Intent = Literal[
    "deadline_question",
    "account_question",
    "third_party_question",
    "cancel_request",
    "open_question",
    "other",
]
INTENTS: tuple[Intent, ...] = get_args(Intent.__value__)


class LLMUnavailableError(Exception):
    """O modelo não respondeu ou não está configurado. O atendimento segue sem ele."""


class IntentClassifier(Protocol):
    async def classify(self, utterance: str, held: PaymentForCustomer) -> Intent:
        """A intenção da fala do gerente. Uma resposta fora do conjunto vira "other".

        Recebe o PIX do atendimento, como a cliente o vê: sem ele, o modelo não
        distingue uma pergunta sobre esse PIX de uma sobre outro pagamento dela.
        """
        ...


class CaseLookup(Protocol):
    """As leituras que o passo com autonomia pode fazer, presas à cliente do caso.

    O modelo escolhe o que ler, mas não escolhe de quem: o id da cliente fica
    no código. E só volta o que pode ser dito à cliente.
    """

    async def recent_payments(self, limit: int) -> Sequence[PaymentForCustomer]: ...

    async def search_guidance(self, query: str) -> GuidanceForCustomer:
        """Os trechos da base que podem ser ditos à cliente. Os do gerente ficam no código."""
        ...


class LanguageModel(Protocol):
    async def draft_reply(self, utterance: str, facts: Sequence[ForCustomer]) -> str:
        """A fala sugerida à cliente para o que o gerente relatou.

        Recebe só seções ForCustomer: o que é do gerente não chega ao prompt
        da fala, e o mypy recusa quem tentar passar.
        """
        ...

    async def answer_question(self, utterance: str, facts: Sequence[ForCustomer], lookup: CaseLookup) -> str:
        """A fala sugerida para uma pergunta aberta, com leituras escolhidas pelo modelo.

        Os fatos do caso vão no prompt. O lookup traz o que não está neles, com
        um limite de chamadas, e também só devolve seções ForCustomer.
        """
        ...


class NoLanguageModel:
    """Sem modelo configurado: toda etapa de LLM fica indisponível."""

    async def classify(self, utterance: str, held: PaymentForCustomer) -> Intent:
        raise LLMUnavailableError("nenhum modelo configurado")

    async def draft_reply(self, utterance: str, facts: Sequence[ForCustomer]) -> str:
        raise LLMUnavailableError("nenhum modelo configurado")

    async def answer_question(self, utterance: str, facts: Sequence[ForCustomer], lookup: CaseLookup) -> str:
        raise LLMUnavailableError("nenhum modelo configurado")
