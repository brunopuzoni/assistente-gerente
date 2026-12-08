"""As etapas de LLM com o Claude, pela API da Anthropic (ADR 0006).

Implementa o IntentClassifier e o LanguageModel de llm.py. Toda falha da API,
recusa ou resposta incompleta vira LLMUnavailableError: o grafo já sabe seguir
sem o LLM, e o gerente vê um aviso em vez de um erro.
"""

import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Literal, Self

from anthropic import APIError, AsyncAnthropic, OpenTelemetryOptions
from anthropic.types import Message, ParsedMessage
from pydantic import BaseModel, ConfigDict, ValidationError

from assistant import telemetry
from assistant.config import Settings
from assistant.contract import ForCustomer
from assistant.llm import Intent, LLMUnavailableError
from assistant.prompts import (
    CLASSIFY_PROMPT_VERSION,
    CLASSIFY_SYSTEM,
    REPLY_PROMPT_VERSION,
    REPLY_SYSTEM,
    classify_message,
    reply_message,
)

log = logging.getLogger(__name__)

# O gerente está com a cliente na frente: melhor o aviso de indisponível em
# poucos segundos do que a fala certa depois de meio minuto. Com um retry, o
# pior caso fica em cerca de 2 x TIMEOUT_SECONDS.
TIMEOUT_SECONDS = 10.0
MAX_RETRIES = 1

type Effort = Literal["low", "medium", "high"]

# A classificação é uma escolha num conjunto fechado: esforço baixo basta. A
# fala pede um pouco mais de cuidado com o tom e com as regras do prompt.
CLASSIFY_EFFORT: Effort = "low"
REPLY_EFFORT: Effort = "medium"
# O raciocínio do modelo conta no max_tokens. Folga para ele, sem deixar uma
# resposta desandar.
CLASSIFY_MAX_TOKENS = 2048
REPLY_MAX_TOKENS = 4096


# Fixado em código: passar a opção faz o SDK ignorar as variáveis
# ANTHROPIC_OPEN_TELEMETRY*, e uma delas poria nos spans o prompt e a resposta,
# com os fatos do caso (ADR 0010). Sem propagação, o trace id não vai para a
# API: ele só serviria ao tracing do lado da Anthropic, que a POC não usa.
OPEN_TELEMETRY: OpenTelemetryOptions = {"traces": {"content_mode": "metadata_only"}, "propagation": False}


class _IntentChoice(BaseModel):
    """O formato da saída estruturada: a API restringe a intenção ao enum."""

    model_config = ConfigDict(extra="forbid")

    intent: Intent


class ClaudeLLM:
    """As etapas de LLM do atendimento, cada uma com o seu modelo."""

    def __init__(self, client: AsyncAnthropic, classifier_model: str, reply_model: str) -> None:
        self._client = client
        self._classifier_model = classifier_model
        self._reply_model = reply_model

    @classmethod
    def from_settings(cls, settings: Settings) -> Self | None:
        """O modelo configurado, ou None sem chave de API."""
        if settings.anthropic_api_key is None:
            return None
        client = AsyncAnthropic(
            api_key=settings.anthropic_api_key.get_secret_value(),
            timeout=TIMEOUT_SECONDS,
            max_retries=MAX_RETRIES,
            open_telemetry=OPEN_TELEMETRY,
        )
        return cls(client, settings.classifier_model, settings.reply_model)

    async def classify(self, utterance: str) -> Intent:
        async def call() -> ParsedMessage[_IntentChoice]:
            return await self._client.messages.parse(
                model=self._classifier_model,
                max_tokens=CLASSIFY_MAX_TOKENS,
                system=CLASSIFY_SYSTEM,
                messages=[{"role": "user", "content": classify_message(utterance)}],
                output_config={"effort": CLASSIFY_EFFORT},
                output_format=_IntentChoice,
            )

        response = await self._run("classify", self._classifier_model, CLASSIFY_PROMPT_VERSION, call)
        choice = response.parsed_output
        # Com a saída estruturada e o fim normal, sempre há uma escolha. Se
        # não houver, vale o que o protocolo diz para fora do conjunto.
        return choice.intent if choice is not None else "other"

    async def draft_reply(self, utterance: str, facts: Sequence[ForCustomer]) -> str:
        async def call() -> Message:
            return await self._client.messages.create(
                model=self._reply_model,
                max_tokens=REPLY_MAX_TOKENS,
                system=REPLY_SYSTEM,
                messages=[{"role": "user", "content": reply_message(utterance, facts)}],
                output_config={"effort": REPLY_EFFORT},
            )

        response = await self._run("draft_reply", self._reply_model, REPLY_PROMPT_VERSION, call)
        text = "".join(block.text for block in response.content if block.type == "text").strip()
        if not text:
            raise LLMUnavailableError("o modelo não devolveu a fala")
        return text

    async def _run[M: Message](
        self, stage: str, model: str, prompt_version: str, call: Callable[[], Awaitable[M]]
    ) -> M:
        """Chama a API, registra a chamada e traduz toda falha em LLMUnavailableError.

        O log tem a etapa, o modelo, a versão do prompt, a latência, os tokens
        e o desfecho. Nunca o texto: nem o prompt, nem a resposta.
        """
        start = time.monotonic()
        outcome = "ok"
        response: M | None = None
        try:
            response = await call()
        except APIError as err:
            outcome = type(err).__name__
            raise LLMUnavailableError("o modelo não respondeu") from err
        except ValidationError as err:
            # O parse valida o JSON da saída estruturada. Só falha com a
            # resposta cortada ou recusada, que o stop_reason pegaria abaixo.
            outcome = "invalid_output"
            raise LLMUnavailableError("o modelo devolveu uma resposta incompleta") from err
        finally:
            usage = response.usage if response is not None else None
            if response is not None and response.stop_reason != "end_turn":
                outcome = f"stop_{response.stop_reason}"
            duration = time.monotonic() - start
            log.info(
                "llm call",
                extra={
                    "stage": stage,
                    "model": model,
                    "prompt_version": prompt_version,
                    "duration_ms": round(duration * 1000),
                    "input_tokens": usage.input_tokens if usage else None,
                    "output_tokens": usage.output_tokens if usage else None,
                    "outcome": outcome,
                },
            )
            telemetry.record_llm_call(
                stage=stage,
                model=model,
                prompt_version=prompt_version,
                duration_s=duration,
                input_tokens=usage.input_tokens if usage else None,
                output_tokens=usage.output_tokens if usage else None,
                error_type=None if outcome == "ok" else outcome,
            )
        # Recusa, max_tokens ou pausa: o texto, se houver, está incompleto ou
        # não é uma resposta. Melhor o aviso do que meia fala.
        if response.stop_reason != "end_turn":
            raise LLMUnavailableError(f"o modelo parou sem concluir ({response.stop_reason})")
        return response
