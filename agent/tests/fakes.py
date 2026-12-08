"""Fakes das etapas de LLM, para nenhum teste chamar um modelo de verdade, e falhas do banco."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import UUID

from mcp import Client

from assistant.bank import BankClient, UnavailableError
from assistant.contract import CancelResult, CaseID, ForCustomer, PaymentID
from assistant.llm import Intent, LLMUnavailableError


@dataclass
class FakeClassifier:
    """Devolve a intenção cadastrada para a fala, ou "other"."""

    intents: dict[str, Intent] = field(default_factory=dict)
    down: bool = False
    seen: list[str] = field(default_factory=list)

    async def classify(self, utterance: str) -> Intent:
        self.seen.append(utterance)
        if self.down:
            raise LLMUnavailableError("fake fora do ar")
        return self.intents.get(utterance, "other")


@dataclass
class FakeLanguageModel:
    """Devolve um texto fixo e guarda o que recebeu, para os testes conferirem o prompt."""

    reply: str = "Entendo a sua preocupação. O pagamento está em análise."
    down: bool = False
    seen: list[tuple[str, tuple[ForCustomer, ...]]] = field(default_factory=list)

    async def draft_reply(self, utterance: str, facts: Sequence[ForCustomer]) -> str:
        self.seen.append((utterance, tuple(facts)))
        if self.down:
            raise LLMUnavailableError("fake fora do ar")
        return self.reply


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
