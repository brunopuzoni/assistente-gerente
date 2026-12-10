"""As regras de um atendimento, sem entrada nem saída: o CLI e a UI conduzem a conversa por aqui.

Cada operação é uma rodada do grafo. O estado do atendimento vive no
checkpoint, com o case_id como thread_id; aqui fica só a última fala
sugerida, para o feedback do gerente, e ela é dado puro, que quem chama
pode guardar entre uma rodada e outra.
"""

from dataclasses import dataclass, field
from typing import Any, Literal, cast

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command
from opentelemetry.trace import SpanContext

from assistant import telemetry
from assistant.contract import CancelResult, CaseID, CaseResolution, Handoff, RecordResult
from assistant.graph import CaseGraph, round_input, thread_config
from assistant.nodes import Deps
from assistant.state import CaseState, CloseRequest, Proposal, SuggestedReply

type Rating = Literal["sent", "telemetry_off", "no_reply", "already_rated"]


class ActionStalledError(Exception):
    """Uma ação aprovada caiu no meio: nenhuma rodada nova antes de retomá-la."""


class ApprovalPendingError(Exception):
    """Há uma proposta esperando o gerente: nenhuma rodada nova antes de aprovar ou recusar."""


class NothingToResumeError(Exception):
    """Não há aprovação pendente nem ação caída para retomar."""


@dataclass(frozen=True)
class Round:
    """O resultado de uma execução do grafo."""

    state: CaseState
    # A ação que espera a aprovação do gerente, quando o grafo pausou.
    proposal: Proposal | None
    # O span da rodada, para quem mostra o trace ao gerente.
    span_context: SpanContext

    @property
    def ended(self) -> bool:
        """Esta rodada encerrou o caso."""
        match self.state.get("result"):
            case RecordResult(outcome="recorded" | "case_closed") | CancelResult(outcome="case_closed"):
                return True
        return False

    @property
    def read_only(self) -> bool:
        """O caso já estava encerrado quando a rodada o leu."""
        return self.state["handoff"].for_manager.status == "closed"


@dataclass
class LastReply:
    """A última fala sugerida e o span da rodada que a sugeriu, para o feedback ficar ligado a ela no trace."""

    span_context: SpanContext
    reply: SuggestedReply
    rated: bool = False


@dataclass(frozen=True)
class Pending:
    """O que espera o gerente antes de uma rodada nova."""

    proposal: Proposal | None
    stalled: bool


@dataclass
class Attendance:
    graph: CaseGraph
    deps: Deps
    case_id: CaseID
    last_reply: LastReply | None = field(default=None)
    _access_checked: bool = field(default=False, init=False, repr=False)

    async def pending(self) -> Pending:
        await self._ensure_access()
        snapshot = await self.graph.aget_state(self._config)
        proposal = cast(Proposal, snapshot.interrupts[0].value) if snapshot.interrupts else None
        return Pending(proposal=proposal, stalled=_action_dropped(snapshot.next, snapshot.interrupts))

    async def stalled(self) -> bool:
        """A ação aprovada caiu no meio: o grafo parou no nó act, sem pausa para aprovação."""
        return (await self.pending()).stalled

    async def open(self) -> Round:
        """Abre o atendimento: lê o caso e resume a conversa com o app.

        Ao reabrir um caso com algo pendente, quem chama mostra o state()
        do checkpoint: a abertura também é uma rodada nova.
        """
        await self._ensure_idle()
        return await self._invoke(round_input(self.case_id), "open")

    async def refresh(self) -> Round:
        """Uma rodada vazia relê a transação: o antifraude pode tê-la liberado
        depois da última fala, e o checkpoint mostraria a velha."""
        await self._ensure_idle()
        return await self._invoke(round_input(self.case_id), "refresh")

    async def say(self, utterance: str) -> Round:
        await self._ensure_idle()
        return await self._invoke(round_input(self.case_id, utterance=utterance), "utterance")

    async def close(self, request: CloseRequest) -> Round:
        await self._ensure_idle()
        return await self._invoke(round_input(self.case_id, close=request), "close")

    async def answer(self, *, approve: bool) -> Round:
        """A resposta do gerente à proposta pendente.

        Sempre True ou False: o LangGraph falha ao retomar com None.
        """
        if (await self.pending()).proposal is None:
            raise NothingToResumeError("Não há proposta esperando aprovação.")
        return await self._invoke(Command(resume=approve), "resume")

    async def resume(self) -> Round:
        """Continua do ponto em que o grafo parou: mostra de novo a proposta
        pendente ou repete a ação que caiu, com a mesma chave de idempotência."""
        pending = await self.pending()
        if pending.proposal is None and not pending.stalled:
            raise NothingToResumeError("Não há ação para retomar.")
        return await self._invoke(None, "resume")

    async def state(self) -> CaseState:
        """O estado da última rodada, lido do checkpoint, sem rodada nova."""
        await self._ensure_access()
        snapshot = await self.graph.aget_state(self._config)
        return cast(CaseState, snapshot.values)

    async def conversation(self) -> Handoff:
        """A conversa não muda no atendimento: vem do checkpoint, sem rodada."""
        return (await self.state())["handoff"]

    def rate(self, *, useful: bool) -> Rating:
        return rate(self.last_reply, useful=useful)

    async def _ensure_access(self) -> None:
        # O checkpoint é por caso, não por gerente: o que está gravado pode ser
        # o atendimento de outro gerente. Antes de mostrar qualquer coisa dele,
        # o servidor confere a carteira com o token de quem pede. Uma leitura
        # por instância; um caso de outra carteira sai como NotFoundError.
        if not self._access_checked:
            await self.deps.bank.get_handoff(self.case_id)
            self._access_checked = True

    async def _ensure_idle(self) -> None:
        # Uma rodada nova começa o grafo do início: descartaria a proposta sem
        # resposta, ou a ação aprovada sem saber se ela rodou.
        pending = await self.pending()
        if pending.stalled:
            raise ActionStalledError("Há uma ação aprovada sem confirmação do banco.")
        if pending.proposal is not None:
            raise ApprovalPendingError("Há uma proposta esperando a sua aprovação.")

    async def _invoke(self, graph_input: CaseState | Command[bool] | None, kind: telemetry.RoundKind) -> Round:
        """Uma execução do grafo, medida (ADR 0010)."""
        with telemetry.round_span(kind) as span:
            # Any: o ainvoke tipa a saída como dict solto; ela é um CaseState mais o __interrupt__.
            out: Any = await self.graph.ainvoke(graph_input, self._config, context=self.deps)
            telemetry.annotate_round(span, out)
        reply = out.get("reply")
        # Ao retomar uma aprovação, a fala da proposta continua no estado: a
        # avaliação fica com a rodada que a sugeriu.
        if reply is not None and (self.last_reply is None or self.last_reply.reply != reply):
            self.last_reply = LastReply(span.get_span_context(), reply)
        elif reply is None and kind in ("utterance", "close"):
            # A avaliação vale para a última rodada: sem isso, um "não útil"
            # depois de uma fala sem sugestão cairia na fala de antes.
            self.last_reply = None
        interrupts = out.get("__interrupt__")
        return Round(
            state=cast(CaseState, out),
            proposal=interrupts[0].value if interrupts else None,
            span_context=span.get_span_context(),
        )

    @property
    def _config(self) -> RunnableConfig:
        return thread_config(self.case_id)


def rate(last: LastReply | None, *, useful: bool) -> Rating:
    """O feedback do gerente sobre a última fala sugerida, uma vez por fala.

    Não precisa do grafo nem do banco: quem guarda o LastReply avalia sem
    abrir conexão.
    """
    if last is None:
        return "no_reply"
    if last.rated:
        return "already_rated"
    sent = telemetry.record_feedback(
        last.span_context, useful=useful, source=last.reply.source, prompt_version=last.reply.prompt_version
    )
    last.rated = True
    return "sent" if sent else "telemetry_off"


def suggested_resolution(state: CaseState) -> CaseResolution | None:
    """O desfecho que o encerramento já traz marcado: o do PIX que este caso cancelou.

    É só uma sugestão da interface. O encerramento continua sendo pedido pelo
    gerente, com as notas dele e uma aprovação à parte: depois do
    cancelamento, a conversa ainda segue (o valor que volta, a orientação de
    segurança).
    """
    match state.get("result"):
        case CancelResult(outcome="cancelled"):
            return "payment_cancelled"
    # Rodadas depois do cancelamento já releram a transação.
    if state["payment"].for_manager.status == "cancelled":
        return "payment_cancelled"
    return None


def _action_dropped(next_nodes: tuple[str, ...], interrupts: tuple[object, ...]) -> bool:
    # Só o act tem efeito no banco. Uma rodada que caiu antes dele, numa
    # leitura ou no LLM, não deixa nada pela metade: a próxima a substitui.
    return "act" in next_nodes and not interrupts
