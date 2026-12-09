"""A tela do gerente, em Streamlit: o mesmo atendimento do CLI, com as audiências lado a lado.

O Streamlit roda o script de novo a cada clique. O estado do atendimento
não vive aqui: vive no checkpoint, com o case_id como thread_id. Cada ação
abre as conexões, roda uma operação do attendance e fecha tudo; entre um
clique e outro, a sessão do Streamlit guarda só dados (a View).
"""

import asyncio
import atexit
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from importlib.metadata import version
from typing import Literal
from urllib.parse import quote

import streamlit as st
from opentelemetry.trace import SpanContext
from pydantic import ValidationError

from assistant import telemetry
from assistant.attendance import (
    ActionStalledError,
    ApprovalPendingError,
    Attendance,
    LastReply,
    NothingToResumeError,
    Pending,
    Round,
    rate,
)
from assistant.bank import BankClient, BankError
from assistant.claude import ClaudeLLM
from assistant.cli import RESOLUTIONS, STALLED_NOTICE, format_proposal
from assistant.config import ConfigError, Settings
from assistant.contract import CancelResult, CaseID, Passage, PaymentStatus
from assistant.formatting import format_brl, format_dt
from assistant.graph import build_graph, sqlite_checkpointer
from assistant.llm import NoLanguageModel
from assistant.nodes import Deps
from assistant.state import CaseState, CloseRequest

DEFAULT_CASE = "case_01"
DEFAULT_GRAFANA_URL = "http://localhost:3000"

STATUS_COLORS: dict[PaymentStatus, Literal["orange", "green", "gray", "blue"]] = {
    "held": "orange",
    "released": "green",
    "cancelled": "gray",
    "returned": "blue",
}

# Erros que o gerente pode ler: viram mensagem na tela, nunca stack trace.
SHOWN_ERRORS = (BankError, ConfigError, ActionStalledError, ApprovalPendingError, NothingToResumeError)

type TurnKind = Literal["utterance", "approval", "resume", "refresh", "close"]


@dataclass
class Turn:
    """Uma rodada do histórico da tela."""

    kind: TurnKind
    label: str
    state: CaseState


@dataclass
class View:
    """Tudo o que a tela guarda entre um clique e outro. Só dados: o cliente MCP,
    o do Claude e a conexão do SQLite ficam presos ao event loop em que nasceram,
    e cada ação roda num loop novo."""

    case_id: CaseID
    state: CaseState | None = None
    pending: Pending = field(default_factory=lambda: Pending(proposal=None, stalled=False))
    closed: bool = False
    turns: list[Turn] = field(default_factory=list)
    last_reply: LastReply | None = None
    span_context: SpanContext | None = None
    error: str | None = None
    message: str | None = None
    # A última releitura veio do cancelamento que o próprio gerente aprovou:
    # o aviso de que a transação mudou não é novidade para ele.
    own_change: bool = False

    @property
    def blocked(self) -> bool:
        """Uma rodada nova agora seria recusada, ou o caso acabou."""
        return self.closed or self.pending.proposal is not None or self.pending.stalled


@asynccontextmanager
async def connect(case_id: CaseID, last_reply: LastReply | None) -> AsyncIterator[Attendance]:
    """As conexões de uma ação. Reabrir tudo por ação custa menos de 0,1 s."""
    settings = Settings.from_env()
    settings.state_db.parent.mkdir(parents=True, exist_ok=True)
    async with BankClient.connect(settings) as bank, sqlite_checkpointer(settings.state_db) as checkpointer:
        # Sem chave, a tela segue só com os fatos, como o CLI (ADR 0006).
        llm = ClaudeLLM.from_settings(settings) or NoLanguageModel()
        yield Attendance(build_graph(checkpointer), Deps(bank=bank, classifier=llm, model=llm), case_id, last_reply)


def perform(view: View, action: Callable[[Attendance], Awaitable[Round | None]]) -> Round | None:
    """Roda uma operação do atendimento e atualiza a View com o que o checkpoint diz depois dela."""
    view.error = None
    view.message = None
    view.own_change = False

    async def run() -> Round | None:
        async with connect(view.case_id, view.last_reply) as attendance:
            out: Round | None = None
            try:
                out = await action(attendance)
            except SHOWN_ERRORS as err:
                view.error = str(err)
            # Mesmo quando a ação falhou: uma ação aprovada que caiu deixa o
            # grafo parado no act, e a tela precisa mostrar o "Retomar".
            view.last_reply = attendance.last_reply
            view.pending = await attendance.pending()
            if state := await attendance.state():
                view.state = state
            return out

    try:
        out = asyncio.run(run())
    except SHOWN_ERRORS as err:
        view.error = str(err)
        return None
    if out is not None:
        view.span_context = out.span_context
        view.closed = view.closed or out.ended or out.read_only
    return out


async def open_case(attendance: Attendance) -> Round | None:
    """Abre o caso, ou o retoma de onde parou.

    Com algo pendente, a abertura seria uma rodada nova e descartaria a
    proposta ou a ação caída: os fatos vêm do checkpoint.
    """
    pending = await attendance.pending()
    if pending.proposal is not None or pending.stalled:
        return None
    return await attendance.open()


def with_effect(
    view: View, action: Callable[[Attendance], Awaitable[Round]]
) -> Callable[[Attendance], Awaitable[Round]]:
    """Uma ação que pode cancelar o PIX, seguida da releitura da transação.

    O grafo relê a transação só no começo de cada rodada, e o cancelamento
    acontece no fim: sem a releitura, o selo continuaria "Em análise".
    """

    async def run(attendance: Attendance) -> Round:
        out = await action(attendance)
        match out.state.get("result"):
            case CancelResult(outcome="cancelled") if not out.ended:
                await attendance.refresh()
                view.own_change = True
        return out

    return run


def act(view: View, kind: TurnKind, label: str, action: Callable[[Attendance], Awaitable[Round]]) -> None:
    out = perform(view, action)
    if out is not None:
        view.turns.append(Turn(kind, label, out.state))
    st.rerun()


@st.cache_resource
def _telemetry() -> None:
    """Uma vez por processo: cada rerun configuraria o OpenTelemetry de novo."""
    atexit.register(telemetry.setup(version("assistente-agent")))


def main() -> None:
    st.set_page_config(page_title="Assistente do gerente", layout="wide")
    _telemetry()
    view: View | None = st.session_state.get("view")
    if view is None:
        view = View(case_id=os.environ.get("UI_CASE") or DEFAULT_CASE)
        st.session_state["view"] = view
        with st.spinner("Abrindo o atendimento…"):
            perform(view, open_case)
    render(view)


def render(view: View) -> None:
    st.title(f"Atendimento {view.case_id}")
    if view.error:
        st.error(view.error)
    if view.message:
        st.success(view.message)
    state = view.state
    if state is None:
        if st.button("Tentar de novo"):
            with st.spinner("Abrindo o atendimento…"):
                perform(view, open_case)
            st.rerun()
        return
    _header(view, state)
    left, center, right = st.columns([1, 1.6, 1], gap="medium")
    with left:
        _what_she_heard(state)
    with center:
        _what_you_can_say(view, state)
    with right:
        _only_for_you(state)
    _footer(view)


def _header(view: View, state: CaseState) -> None:
    customer, payment = state["customer"].for_customer, state["payment"].for_customer
    cols = st.columns([1.3, 1, 1.3, 1.2, 1, 1.2])
    cols[0].markdown(f"**Cliente**  \n{_md(customer.name)}")
    cols[1].markdown(f"**PIX**  \n{_md(format_brl(payment.amount_cents))}")
    cols[2].markdown(f"**Para**  \n{_md(payment.recipient_name)}")
    cols[3].markdown(f"**Em**  \n{_md(format_dt(payment.paid_at))}")
    with cols[4]:
        st.markdown("**Situação**")
        st.badge(payment.status_label, color=STATUS_COLORS[state["payment"].for_manager.status])
    deadline = format_dt(payment.review_deadline) if payment.review_deadline is not None else "—"
    cols[5].markdown(f"**Prazo da análise**  \n{_md(deadline)}")
    if (status_change := state.get("status_change")) and not view.own_change:
        st.warning(status_change, icon="⚠️")
    if st.button("Reler a transação", disabled=view.blocked, help="O antifraude pode ter liberado o PIX"):
        with st.spinner("Relendo a transação…"):
            act(view, "refresh", "Transação relida", lambda a: a.refresh())


def _what_she_heard(state: CaseState) -> None:
    st.subheader("O que a cliente já ouviu")
    summary = state.get("summary")
    if summary is None:
        # Sem resumo, a conversa inteira: o gerente nunca fica sem saber o que ela ouviu.
        _conversation(state)
        return
    st.markdown("**Ela disse**")
    st.markdown("\n".join(f"- {_md(item)}" for item in summary.customer_said))
    st.markdown("**O app já informou**")
    st.markdown("\n".join(f"- {_md(item)}" for item in summary.app_told) or "- nada")
    with st.expander("Conversa inteira"):
        _conversation(state)


def _conversation(state: CaseState) -> None:
    for m in state["handoff"].for_customer.messages:
        author = "Cliente" if m.author == "customer" else "App"
        st.markdown(f"`{m.sent_at:%H:%M}` **{author}:** {_md(m.text)}")


def _what_you_can_say(view: View, state: CaseState) -> None:
    st.subheader("O que você pode dizer")
    if view.closed:
        st.info("Atendimento encerrado.")
    if (proposal := view.pending.proposal) is not None:
        with st.container(border=True):
            st.markdown("**Esperando a sua aprovação**")
            st.markdown(_md(format_proposal(proposal, state["payment"])))
            approve, refuse = st.columns(2)
            if approve.button("Aprovar", type="primary", key="approve", use_container_width=True):
                with st.spinner("Executando…"):
                    act(view, "approval", "Você aprovou", with_effect(view, lambda a: a.answer(approve=True)))
            if refuse.button("Recusar", key="refuse", use_container_width=True):
                act(view, "approval", "Você recusou", lambda a: a.answer(approve=False))
    if view.pending.stalled:
        st.warning(STALLED_NOTICE)
        if st.button("Retomar a ação", type="primary"):
            with st.spinner("Retomando…"):
                act(view, "resume", "Ação retomada", with_effect(view, lambda a: a.resume()))
    utterance = st.chat_input("O que a cliente perguntou ou pediu?", disabled=view.blocked)
    if utterance and utterance.strip():
        text = utterance.strip()
        with st.status("Redigindo a fala…"):
            act(view, "utterance", text, lambda a: a.say(text))
    for i, turn in enumerate(reversed(view.turns)):
        _turn(view, turn, latest=i == 0)
    _close_form(view)


def _turn(view: View, turn: Turn, *, latest: bool) -> None:
    with st.container(border=True):
        match turn.kind:
            case "utterance":
                st.markdown(f"**Cliente:** {_md(turn.label)}")
            case _:
                st.caption(turn.label)
        reply = turn.state.get("reply")
        # Depois de uma aprovação, a fala da proposta continua no estado, mas
        # o gerente já a viu: a rodada traz só o desfecho.
        if reply is not None and turn.kind in ("utterance", "close"):
            st.markdown("**Fala sugerida**")
            st.markdown(_md(reply.text))
            passages = {p.id: p for p in _passages(g.for_customer.passages for g in turn.state.get("guidance", ()))}
            if reply.citations:
                cols = st.columns(len(reply.citations))
                for col, citation in zip(cols, reply.citations, strict=True):
                    passage = passages[citation]
                    with col.popover(f"[{citation}]"):
                        st.markdown(f"**{_md(passage.title)}**")
                        st.markdown(_md(passage.text))
            source = "texto fixo" if reply.source == "fixed" else "assistente"
            st.caption(f"✓ Passou no verificador de vazamento · {source}")
            if latest and view.last_reply is not None and view.last_reply.reply == reply:
                _feedback(view)
        if notice := turn.state.get("notice"):
            st.info(notice)


def _feedback(view: View) -> None:
    if view.last_reply is not None and view.last_reply.rated:
        st.caption("Avaliação registrada.")
        return
    useful, not_useful = st.columns(2)
    choice: bool | None = None
    if useful.button("Útil", key="useful", use_container_width=True):
        choice = True
    if not_useful.button("Não útil", key="not_useful", use_container_width=True):
        choice = False
    if choice is None:
        return
    match rate(view.last_reply, useful=choice):
        case "telemetry_off":
            view.message = "Avaliação registrada. A telemetria está desligada: a avaliação não foi enviada."
        case _:
            view.message = "Avaliação registrada."
    st.rerun()


def _close_form(view: View) -> None:
    with st.expander("Encerrar o atendimento"), st.form("close"):
        key = st.selectbox("Desfecho", list(RESOLUTIONS), format_func=lambda k: RESOLUTIONS[k][1])
        notes = st.text_area("Notas do atendimento", max_chars=2000)
        if not st.form_submit_button("Encerrar", disabled=view.blocked):
            return
        resolution, label = RESOLUTIONS[key]
        try:
            request = CloseRequest(resolution=resolution, notes=notes.strip())
        except ValidationError:
            view.error = "As notas precisam ter de 1 a 2000 caracteres. Nada foi registrado."
            st.rerun()
        act(view, "close", f"Pedido de encerramento: {label}", lambda a: a.close(request))


def _only_for_you(state: CaseState) -> None:
    with st.container(border=True):
        st.subheader("Só para você")
        st.caption("Nada daqui vai para a fala da cliente.")
        customer, payment = state["customer"].for_manager, state["payment"].for_manager
        lines = [
            f"- **Segmento:** {_md(customer.segment)}, cliente desde {customer.customer_since:%d/%m/%Y}",
            f"- **Estado da transação:** {payment.status}",
        ]
        if payment.hold_reason is not None:
            lines.append(f"- **Motivo da retenção:** {_md(payment.hold_reason)}")
        st.markdown("\n".join(lines))
        briefing = _passages(g.for_manager.passages for g in state.get("guidance", ()))
        if briefing:
            st.markdown("**Da base de conhecimento**")
            for p in briefing:
                st.markdown(f"**{_md(p.title)}**  \n{_md(p.text)}")


def _footer(view: View) -> None:
    context = view.span_context
    if context is None or not context.is_valid:
        return
    trace_id = format(context.trace_id, "032x")
    if telemetry.enabled(os.environ):
        st.caption(f"Última rodada: trace [{trace_id}]({_trace_url(trace_id)})")
    else:
        st.caption(f"Última rodada: trace {trace_id}")


def _trace_url(trace_id: str) -> str:
    base = os.environ.get("GRAFANA_URL") or DEFAULT_GRAFANA_URL
    panes = (
        '{"t":{"datasource":"tempo","queries":[{"refId":"A","datasource":{"type":"tempo","uid":"tempo"},'
        f'"queryType":"traceql","query":"{trace_id}"}}],"range":{{"from":"now-1h","to":"now"}}}}}}'
    )
    return f"{base}/explore?schemaVersion=1&panes={quote(panes)}"


def _passages(sections: Iterable[Sequence[Passage]]) -> list[Passage]:
    """Os trechos na ordem em que vieram, sem repetir o que duas buscas trouxeram."""
    seen: dict[str, Passage] = {}
    for passages in sections:
        for p in passages:
            seen.setdefault(p.id, p)
    return list(seen.values())


_MARKDOWN_SPECIAL = str.maketrans({c: f"\\{c}" for c in "\\`*_[]<>#|~$"})


def _md(text: str) -> str:
    """Texto do caso ou do modelo como texto, e não como markdown: o "R$" viraria fórmula."""
    return text.translate(_MARKDOWN_SPECIAL)
