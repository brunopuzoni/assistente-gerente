"""Fakes das etapas de LLM, para nenhum teste chamar um modelo de verdade, e falhas do banco."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import UUID

from mcp import Client

from assistant.bank import BankClient, UnavailableError
from assistant.contract import (
    CancelResult,
    CaseID,
    ForCustomer,
    GuidanceForCustomer,
    HandoffForCustomer,
    PaymentForCustomer,
    PaymentID,
)
from assistant.llm import CaseLookup, HandoffSummary, Intent, LLMUnavailableError


@dataclass
class FakeClassifier:
    """Devolve a intenção cadastrada para a fala, ou "other"."""

    intents: dict[str, Intent] = field(default_factory=dict)
    down: bool = False
    seen: list[str] = field(default_factory=list)

    async def classify(self, utterance: str, held: PaymentForCustomer) -> Intent:
        self.seen.append(utterance)
        if self.down:
            raise LLMUnavailableError("fake fora do ar")
        return self.intents.get(utterance, "other")


@dataclass
class FakeLanguageModel:
    """Devolve um texto fixo e guarda o que recebeu, para os testes conferirem o prompt."""

    reply: str = "Entendo a sua preocupação. O pagamento está em análise."
    down: bool = False
    # Os limites das leituras que o answer_question faz, em ordem.
    lookups: list[int] = field(default_factory=list)
    # As buscas na base que o answer_question faz, em ordem, depois das leituras.
    searches: list[str] = field(default_factory=list)
    seen: list[tuple[str, tuple[ForCustomer, ...]]] = field(default_factory=list)
    looked_up: list[PaymentForCustomer] = field(default_factory=list)
    found: list[GuidanceForCustomer] = field(default_factory=list)
    summary: HandoffSummary = field(
        default_factory=lambda: HandoffSummary(
            customer_said=("Teme ter perdido o dinheiro",), app_told=("A análise termina em até 72 horas",)
        )
    )
    summarize_down: bool = False
    summarized: list[HandoffForCustomer] = field(default_factory=list)

    async def summarize_handoff(self, conversation: HandoffForCustomer) -> HandoffSummary:
        self.summarized.append(conversation)
        if self.summarize_down:
            raise LLMUnavailableError("fake fora do ar")
        return self.summary

    async def draft_reply(self, utterance: str, facts: Sequence[ForCustomer]) -> str:
        self.seen.append((utterance, tuple(facts)))
        if self.down:
            raise LLMUnavailableError("fake fora do ar")
        return self.reply

    async def answer_question(self, utterance: str, facts: Sequence[ForCustomer], lookup: CaseLookup) -> str:
        """Faz as leituras cadastradas antes de responder, como o modelo faria."""
        self.seen.append((utterance, tuple(facts)))
        for limit in self.lookups:
            self.looked_up.extend(await lookup.recent_payments(limit))
        for query in self.searches:
            self.found.append(await lookup.search_guidance(query))
        if self.down:
            raise LLMUnavailableError("fake fora do ar")
        return self.reply


@dataclass
class FakeLookup:
    """Uma leitura sem banco, para quem só precisa de um CaseLookup."""

    payments: list[PaymentForCustomer] = field(default_factory=list)

    async def recent_payments(self, limit: int) -> list[PaymentForCustomer]:
        return self.payments[:limit]

    async def search_guidance(self, query: str) -> GuidanceForCustomer:
        return GuidanceForCustomer(passages=())


class LostResponseBank(BankClient):
    """O servidor cancela, mas a resposta se perde no caminho, uma vez."""

    def __init__(self, client: Client) -> None:
        super().__init__(client)
        self.lost = False

    async def cancel_held_payment(self, case_id: CaseID, payment_id: PaymentID, idempotency_key: UUID) -> CancelResult:
        result = await super().cancel_held_payment(case_id, payment_id, idempotency_key)
        if not self.lost:
            self.lost = True
            raise UnavailableError("conexão caiu")
        return result
