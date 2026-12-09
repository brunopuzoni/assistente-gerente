"""O estado de um atendimento, salvo pelo checkpointer a cada passo do grafo.

Há dois grupos de campos. O contexto do caso é carregado na primeira rodada e
fica. Os campos da rodada descrevem a resposta à última fala do gerente e são
zerados no começo de cada rodada, para uma fala velha não reaparecer.
"""

import types
from typing import (
    Annotated,
    Literal,
    TypeAliasType,
    TypedDict,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)
from uuid import UUID, uuid4

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from pydantic import BaseModel, ConfigDict

from assistant.contract import (
    CancelResult,
    CaseID,
    CaseNotes,
    CaseResolution,
    Customer,
    Guidance,
    Handoff,
    PassageID,
    Payment,
    PaymentID,
    RecordResult,
)
from assistant.llm import HandoffSummary, Intent


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def new_idempotency_key() -> UUID:
    """Toda chave nasce aqui, como UUID v4 (contrato das tools)."""
    return uuid4()


class CancelProposal(_Model):
    """Cancelar a transação retida, à espera da aprovação do gerente."""

    kind: Literal["cancel_payment"] = "cancel_payment"
    payment_id: PaymentID
    # Gerada junto com a proposta, antes da pausa: ao retomar, o nó de ação
    # repete esta chave, e o servidor executa o efeito uma vez só.
    idempotency_key: UUID


class RecordProposal(_Model):
    """Registrar o desfecho e encerrar o caso, à espera da aprovação do gerente."""

    kind: Literal["record_case"] = "record_case"
    resolution: CaseResolution
    notes: CaseNotes
    idempotency_key: UUID


type Proposal = CancelProposal | RecordProposal


class CloseRequest(_Model):
    """O gerente pede para encerrar o atendimento, com o desfecho e as notas."""

    resolution: CaseResolution
    notes: CaseNotes


class SuggestedReply(_Model):
    """A fala sugerida à cliente e de onde ela veio."""

    text: str
    # "fixed" é texto escrito em código, sem LLM: a resposta segura sobre
    # terceiros e a orientação de segurança.
    source: Literal["llm", "fixed"]
    # A versão do prompt que gerou a fala, para a avaliação do gerente
    # apontar para ela. Só existe quando source é "llm".
    prompt_version: str | None = None
    # Os trechos da base que a fala cita, já fora do texto. O verificador
    # confere que cada um veio de um for_customer recuperado nesta rodada.
    citations: tuple[PassageID, ...] = ()


class CaseState(TypedDict, total=False):
    """O estado do grafo, e também o tipo do que cada nó devolve.

    Todos os campos são opcionais porque um nó devolve só o que mudou, e o
    grafo faz o merge. Com o tipo, o mypy recusa um campo com nome errado.
    """

    case_id: CaseID

    # Contexto do caso, carregado na primeira rodada.
    handoff: Handoff
    customer: Customer
    # O resumo da conversa com o app, gerado uma vez na abertura. Sem ele (o
    # LLM fora do ar), o CLI mostra a conversa inteira, e uma rodada vazia
    # depois tenta de novo.
    summary: HandoffSummary | None
    # Relida a cada rodada: o antifraude pode liberar a transação no meio
    # do atendimento.
    payment: Payment

    # Entrada da rodada: uma fala do gerente ou um pedido de encerramento.
    utterance: str | None
    close: CloseRequest | None

    # Saída da rodada.
    intent: Intent | None
    reply: SuggestedReply | None
    notice: str | None
    proposal: Proposal | None
    approved: bool | None
    result: CancelResult | RecordResult | None
    # Aviso fixo, montado em código, quando a transação mudou de situação
    # desde a rodada anterior: o antifraude pode liberá-la no meio do
    # atendimento, e o gerente precisa saber mesmo sem LLM.
    status_change: str | None
    # O que o passo com autonomia leu do banco nesta rodada. O verificador
    # precisa das seções do gerente desses pagamentos para barrar a fala.
    looked_up: tuple[Payment, ...]
    # Tudo o que a base de conhecimento devolveu nesta rodada, pela consulta
    # fixa da intenção ou pelo passo com autonomia. As seções da cliente são
    # o que a fala pode citar; as do gerente vão para o briefing.
    guidance: tuple[Guidance, ...]


def _models_in(annotation: object) -> set[type[BaseModel]]:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return {annotation}
    if isinstance(annotation, TypeAliasType):
        return _models_in(annotation.__value__)
    if get_origin(annotation) in (Union, types.UnionType, Annotated, tuple):
        return set().union(*(_models_in(arg) for arg in get_args(annotation)))
    return set()


def state_models() -> set[type[BaseModel]]:
    """Os modelos pydantic que podem aparecer no estado, lidos das anotações."""
    hints = get_type_hints(CaseState, include_extras=True)
    return set().union(*(_models_in(hint) for hint in hints.values()))


def checkpoint_serializer() -> JsonPlusSerializer:
    """O serializador do checkpoint, que só reconstrói os modelos do estado.

    Ler um tipo qualquer de um checkpoint é um vetor de execução de código,
    por isso a lista é explícita. Ela sai das anotações de CaseState, e não
    de uma lista à mão: um tipo fora dela voltaria como dict, em silêncio.
    """
    allowed = sorted((m.__module__, m.__qualname__) for m in state_models())
    return JsonPlusSerializer(allowed_msgpack_modules=allowed)
