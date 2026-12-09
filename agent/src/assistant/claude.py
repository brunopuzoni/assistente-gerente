"""As etapas de LLM com o Claude, pela API da Anthropic (ADR 0006).

Implementa o IntentClassifier e o LanguageModel de llm.py. Toda falha da API,
recusa ou resposta incompleta vira LLMUnavailableError: o grafo já sabe seguir
sem o LLM, e o gerente vê um aviso em vez de um erro.
"""

import functools
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Literal, Self

from anthropic import APIError, AsyncAnthropic, OpenTelemetryOptions
from anthropic.types import (
    Message,
    MessageParam,
    ParsedMessage,
    ToolChoiceParam,
    ToolParam,
    ToolResultBlockParam,
    ToolUseBlock,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from assistant import telemetry
from assistant.config import Settings
from assistant.contract import ForCustomer, HandoffForCustomer, PaymentForCustomer
from assistant.llm import CaseLookup, HandoffSummary, Intent, LLMUnavailableError
from assistant.prompts import (
    ANSWER_PROMPT_VERSION,
    ANSWER_SYSTEM,
    CLASSIFY_PROMPT_VERSION,
    CLASSIFY_SYSTEM,
    REPLY_PROMPT_VERSION,
    REPLY_SYSTEM,
    SUMMARY_PROMPT_VERSION,
    SUMMARY_SYSTEM,
    classify_message,
    render_guidance,
    render_payments,
    reply_message,
    summary_message,
)

log = logging.getLogger(__name__)

# O gerente está com a cliente na frente: melhor o aviso de indisponível em
# poucos segundos do que a fala certa depois de meio minuto. Com um retry, o
# pior caso fica em cerca de 2 x TIMEOUT_SECONDS.
TIMEOUT_SECONDS = 10.0
MAX_RETRIES = 1

type Effort = Literal["low", "medium", "high"]

# A classificação é uma escolha num conjunto fechado: esforço baixo basta.
CLASSIFY_EFFORT: Effort = "low"
# Com medium, o raciocínio era quase todo o tempo da fala (cerca de 640 tokens,
# 3,6 s), com a cliente esperando. Com low, a avaliação passou igual e a fala
# caiu para 1,7 s. Sem raciocínio, o passo com autonomia deixou de chamar as
# tools e escreveu o raciocínio na fala (ADR 0006).
REPLY_EFFORT: Effort = "low"
# O resumo só reorganiza uma conversa curta, sem regra a aplicar.
SUMMARY_EFFORT: Effort = "low"
ANSWER_EFFORT: Effort = "low"
# O raciocínio do modelo conta no max_tokens. Folga para ele, sem deixar uma
# resposta desandar.
CLASSIFY_MAX_TOKENS = 2048
REPLY_MAX_TOKENS = 4096
SUMMARY_MAX_TOKENS = 2048
ANSWER_MAX_TOKENS = 4096
# Cada leitura custa uma ida ao banco e mais uma chamada ao modelo, com a
# cliente esperando. Passado o limite, o modelo responde com o que já leu.
MAX_TOOL_CALLS = 3

RECENT_PAYMENTS_TOOL: ToolParam = {
    "name": "list_recent_payments",
    "description": (
        "Lista os pagamentos mais recentes da cliente deste atendimento, do mais novo para o mais antigo, "
        "com valor, destinatário, data e situação de cada um. Use quando a pergunta for sobre um pagamento "
        "da cliente que não está nos fatos."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 10,
                "description": "Quantos pagamentos trazer, de 1 a 10.",
            }
        },
        "required": ["limit"],
        "additionalProperties": False,
    },
}

SEARCH_GUIDANCE_TOOL: ToolParam = {
    "name": "search_guidance",
    "description": (
        "Busca na base de conhecimento do banco os trechos que podem ser ditos à cliente: regras do PIX e "
        "da devolução pelo MED, prazos, cancelamento, golpes comuns e orientação de segurança. Cada trecho "
        "vem com um id entre colchetes, para citar na fala. Use quando a pergunta for sobre uma regra, um "
        "prazo, um procedimento ou uma orientação que não está nos fatos. A busca é por palavras: use os "
        "termos do assunto, como prazo, devolução, MED, cancelar ou golpe."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "minLength": 3,
                "maxLength": 300,
                "description": "A pergunta, em poucas palavras, sem dados da cliente.",
            }
        },
        "required": ["query"],
        "additionalProperties": False,
    },
}
ANSWER_TOOLS: list[ToolParam] = [RECENT_PAYMENTS_TOOL, SEARCH_GUIDANCE_TOOL]


# Fixado em código: passar a opção faz o SDK ignorar as variáveis
# ANTHROPIC_OPEN_TELEMETRY*, e uma delas poria nos spans o prompt e a resposta,
# com os fatos do caso (ADR 0010). Sem propagação, o trace id não vai para a
# API: ele só serviria ao tracing do lado da Anthropic, que a POC não usa.
OPEN_TELEMETRY: OpenTelemetryOptions = {"traces": {"content_mode": "metadata_only"}, "propagation": False}


class _IntentChoice(BaseModel):
    """O formato da saída estruturada: a API restringe a intenção ao enum."""

    model_config = ConfigDict(extra="forbid")

    intent: Intent


class _RecentPaymentsInput(BaseModel):
    """A entrada da leitura, conferida no código: o schema da tool só orienta o modelo."""

    model_config = ConfigDict(extra="forbid", strict=True)

    limit: int = Field(ge=1, le=10)


class _SearchGuidanceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    query: str = Field(min_length=3, max_length=300)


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

    async def classify(self, utterance: str, held: PaymentForCustomer) -> Intent:
        async def call() -> ParsedMessage[_IntentChoice]:
            return await self._client.messages.parse(
                model=self._classifier_model,
                max_tokens=CLASSIFY_MAX_TOKENS,
                system=CLASSIFY_SYSTEM,
                messages=[{"role": "user", "content": classify_message(utterance, held)}],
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
        return _reply_text(response)

    async def summarize_handoff(self, conversation: HandoffForCustomer) -> HandoffSummary:
        async def call() -> ParsedMessage[HandoffSummary]:
            return await self._client.messages.parse(
                model=self._reply_model,
                max_tokens=SUMMARY_MAX_TOKENS,
                system=SUMMARY_SYSTEM,
                messages=[{"role": "user", "content": summary_message(conversation)}],
                output_config={"effort": SUMMARY_EFFORT},
                output_format=HandoffSummary,
            )

        response = await self._run("summarize_handoff", self._reply_model, SUMMARY_PROMPT_VERSION, call)
        if response.parsed_output is None:
            raise LLMUnavailableError("o modelo não devolveu o resumo")
        return response.parsed_output

    async def answer_question(self, utterance: str, facts: Sequence[ForCustomer], lookup: CaseLookup) -> str:
        """O loop de tool use do passo com autonomia, escrito à mão (ADR 0005).

        O modelo só vê as tools de leitura, a de pagamentos presa à cliente do
        caso, e os resultados voltam só com as seções ForCustomer. Toda falha do modelo
        vira LLMUnavailableError; um erro do banco sobe como nas outras leituras.
        """
        messages: list[MessageParam] = [{"role": "user", "content": reply_message(utterance, facts)}]
        tool_calls = 0
        while True:
            # Sem leituras sobrando, a tool continua declarada, para o histórico
            # com os tool_use seguir válido, mas o modelo não pode mais chamá-la.
            choice: ToolChoiceParam = {"type": "auto"} if tool_calls < MAX_TOOL_CALLS else {"type": "none"}
            call = functools.partial(self._answer_call, list(messages), choice)
            response = await self._run(
                "answer_question", self._reply_model, ANSWER_PROMPT_VERSION, call, ok_stops=("end_turn", "tool_use")
            )
            uses = [block for block in response.content if block.type == "tool_use"]
            if response.stop_reason == "end_turn" or not uses:
                return _reply_text(response)
            messages.append({"role": "assistant", "content": response.content})
            results: list[ToolResultBlockParam] = []
            for use in uses:
                tool_calls += 1
                if tool_calls > MAX_TOOL_CALLS:
                    results.append(_tool_error(use, "Limite de leituras atingido. Responda com o que já tem."))
                else:
                    results.append(await _run_tool(use, lookup))
            messages.append({"role": "user", "content": results})

    async def _answer_call(self, messages: list[MessageParam], choice: ToolChoiceParam) -> Message:
        return await self._client.messages.create(
            model=self._reply_model,
            max_tokens=ANSWER_MAX_TOKENS,
            system=ANSWER_SYSTEM,
            tools=ANSWER_TOOLS,
            tool_choice=choice,
            messages=messages,
            output_config={"effort": ANSWER_EFFORT},
        )

    async def _run[M: Message](
        self,
        stage: str,
        model: str,
        prompt_version: str,
        call: Callable[[], Awaitable[M]],
        ok_stops: tuple[str, ...] = ("end_turn",),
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
            if response is not None and response.stop_reason not in ok_stops:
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
        if response.stop_reason not in ok_stops:
            raise LLMUnavailableError(f"o modelo parou sem concluir ({response.stop_reason})")
        return response


def _reply_text(response: Message) -> str:
    text = "".join(block.text for block in response.content if block.type == "text").strip()
    if not text:
        raise LLMUnavailableError("o modelo não devolveu a fala")
    return text


async def _run_tool(use: ToolUseBlock, lookup: CaseLookup) -> ToolResultBlockParam:
    """Executa a leitura pedida. Uma entrada fora do esperado volta ao modelo como erro."""
    if use.name == RECENT_PAYMENTS_TOOL["name"]:
        try:
            payments_args = _RecentPaymentsInput.model_validate(use.input)
        except ValidationError:
            return _tool_error(use, "Entrada inválida: limit deve ser um inteiro de 1 a 10.")
        content = render_payments(await lookup.recent_payments(payments_args.limit))
    elif use.name == SEARCH_GUIDANCE_TOOL["name"]:
        try:
            search_args = _SearchGuidanceInput.model_validate(use.input)
        except ValidationError:
            return _tool_error(use, "Entrada inválida: query deve ser um texto de 3 a 300 caracteres.")
        content = render_guidance(await lookup.search_guidance(search_args.query))
    else:
        return _tool_error(use, "Ferramenta desconhecida.")
    return {"type": "tool_result", "tool_use_id": use.id, "content": content}


def _tool_error(use: ToolUseBlock, text: str) -> ToolResultBlockParam:
    return {"type": "tool_result", "tool_use_id": use.id, "content": text, "is_error": True}
