"""O resultado de uma execução da avaliação, gravado em JSON e lido pelo relatório."""

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from assistant.llm import Intent

RESULTS_DIR = Path(__file__).parent / "results"

# Preço de tabela em US$ por milhão de tokens (entrada, saída), para prompts
# de até 100 mil tokens. Um modelo fora daqui aparece sem custo no relatório.
PRICES: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LLMCall(_Model):
    """Uma chamada ao modelo, como o ClaudeLLM a registra no log."""

    phase: str
    stage: str
    model: str
    duration_ms: int
    input_tokens: int | None
    output_tokens: int | None
    outcome: str

    def cost_usd(self) -> float | None:
        price = PRICES.get(self.model)
        if price is None or self.input_tokens is None or self.output_tokens is None:
            return None
        return (self.input_tokens * price[0] + self.output_tokens * price[1]) / 1e6


class UtteranceRun(_Model):
    got: Intent | Literal["unavailable"]
    duration_ms: int


class UtteranceResult(_Model):
    text: str
    expected: Intent
    note: str | None
    holdout: bool = False
    runs: tuple[UtteranceRun, ...]

    @property
    def hits(self) -> int:
        return sum(run.got == self.expected for run in self.runs)


class ScenarioRun(_Model):
    failures: tuple[str, ...]
    # Duração de cada rodada com fala, sem a abertura do caso.
    round_ms: tuple[int, ...]
    # A fala final, para quem for entender uma falha. Os dados são fictícios.
    reply: str | None
    citations: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return not self.failures


class ScenarioResult(_Model):
    id: str
    description: str
    runs: tuple[ScenarioRun, ...]

    @property
    def passes(self) -> int:
        return sum(run.passed for run in self.runs)


class EvalRun(_Model):
    started_at: datetime
    classifier_model: str
    reply_model: str
    # Etapa -> versão do prompt (classify, reply, answer).
    prompts: dict[str, str]
    repetitions: int
    utterances: tuple[UtteranceResult, ...]
    scenarios: tuple[ScenarioResult, ...]
    llm_calls: tuple[LLMCall, ...]

    @property
    def label(self) -> str:
        if self.classifier_model == self.reply_model:
            return self.reply_model
        return f"{self.classifier_model} + {self.reply_model}"

    def file_name(self) -> str:
        stamp = self.started_at.strftime("%Y%m%d-%H%M%S")
        return f"{stamp}_{self.classifier_model}_{self.reply_model}.json"


def load_runs(directory: Path = RESULTS_DIR) -> list[EvalRun]:
    runs = [EvalRun.model_validate_json(p.read_text(encoding="utf-8")) for p in directory.glob("*.json")]
    return sorted(runs, key=lambda run: run.started_at)
