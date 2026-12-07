"""Fakes das etapas de LLM: nenhum teste chama um modelo de verdade."""

from collections.abc import Sequence
from dataclasses import dataclass, field

from assistant.contract import ForCustomer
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
