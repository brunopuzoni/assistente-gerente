"""As etapas do atendimento que usam um LLM, atrás de interfaces (ADR 0006).

O grafo depende só destes protocolos. A implementação com a API da Anthropic
e os fakes dos testes são intercambiáveis, e trocar de modelo ou de provedor
não muda o grafo.
"""

from collections.abc import Sequence
from typing import Literal, Protocol, get_args

from assistant.contract import ForCustomer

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
    async def classify(self, utterance: str) -> Intent:
        """A intenção da fala do gerente. Uma resposta fora do conjunto vira "other"."""
        ...


class LanguageModel(Protocol):
    async def draft_reply(self, utterance: str, facts: Sequence[ForCustomer]) -> str:
        """A fala sugerida à cliente para o que o gerente relatou.

        Recebe só seções ForCustomer: o que é do gerente não chega ao prompt
        da fala, e o mypy recusa quem tentar passar.
        """
        ...


class NoLanguageModel:
    """Sem modelo configurado: toda etapa de LLM fica indisponível."""

    async def classify(self, utterance: str) -> Intent:
        raise LLMUnavailableError("nenhum modelo configurado")

    async def draft_reply(self, utterance: str, facts: Sequence[ForCustomer]) -> str:
        raise LLMUnavailableError("nenhum modelo configurado")
