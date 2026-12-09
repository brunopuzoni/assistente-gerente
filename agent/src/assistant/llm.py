"""As etapas do atendimento que usam um LLM, atrás de interfaces (ADR 0006).

O grafo depende só destes protocolos. A implementação com a API da Anthropic
e os fakes dos testes são intercambiáveis, e trocar de modelo ou de provedor
não muda o grafo.
"""

from collections.abc import Sequence
from typing import Annotated, Literal, Protocol, get_args

from pydantic import BaseModel, ConfigDict, Field

from assistant.contract import ForCustomer, GuidanceForCustomer, HandoffForCustomer, PaymentForCustomer

type Intent = Literal[
    "deadline_question",
    "account_question",
    "third_party_question",
    "cancel_request",
    "open_question",
    "other",
]
INTENTS: tuple[Intent, ...] = get_args(Intent.__value__)


# Os limites são um teto contra uma resposta que desandou, não o tamanho
# pedido: o prompt pede até três frases curtas por lista. A API não aplica
# limite de itens no schema, e um quarto item derrubaria um resumo bom. Quanto
# o modelo segue o pedido, a avaliação mede.
type SummaryItem = Annotated[str, Field(min_length=1, max_length=300)]


class HandoffSummary(BaseModel):
    """O resumo da conversa da cliente com o app, para o gerente ler na abertura.

    Também é o formato da saída estruturada. Uma resposta fora dos limites
    vira indisponível, e o CLI mostra a conversa inteira.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    # O que a cliente disse, perguntou, pediu ou teme.
    customer_said: tuple[SummaryItem, ...] = Field(min_length=1, max_length=6)
    # O que o app já informou ou prometeu a ela. Pode ser nada.
    app_told: tuple[SummaryItem, ...] = Field(max_length=6)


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

    async def summarize_handoff(self, conversation: HandoffForCustomer) -> HandoffSummary:
        """O que a cliente disse e o que o app já informou, para o gerente ler na abertura.

        Recebe só a conversa, que a cliente já viu: o resumo não tem como
        trazer o motivo da retenção nem nada do gerente.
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

    async def summarize_handoff(self, conversation: HandoffForCustomer) -> HandoffSummary:
        raise LLMUnavailableError("nenhum modelo configurado")
