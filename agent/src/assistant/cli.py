"""Linha de comando do gerente: abre um atendimento pelo case_id e conduz a conversa.

Cada linha digitada é uma rodada do grafo. Uma ação com efeito pausa o grafo,
e o CLI só segue depois que o gerente aprova ou descarta.
"""

import argparse
import asyncio
import sys
import threading
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from importlib.metadata import version
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command
from opentelemetry.trace import SpanContext
from pydantic import ValidationError

from assistant import telemetry
from assistant.bank import BankClient, BankError
from assistant.claude import ClaudeLLM
from assistant.config import ConfigError, Settings
from assistant.contract import (
    CancelResult,
    CaseID,
    CaseResolution,
    Customer,
    Guidance,
    Handoff,
    Passage,
    Payment,
    RecordResult,
)
from assistant.formatting import format_brl, format_dt
from assistant.graph import CaseGraph, build_graph, round_input, sqlite_checkpointer, thread_config
from assistant.llm import HandoffSummary, NoLanguageModel
from assistant.nodes import Deps
from assistant.state import CancelProposal, CaseState, CloseRequest, Proposal, RecordProposal, SuggestedReply

RESOLUTIONS: dict[str, tuple[CaseResolution, str]] = {
    "1": ("payment_kept", "pagamento mantido"),
    "2": ("payment_cancelled", "pagamento cancelado"),
    "3": ("no_decision", "sem decisão"),
}
RESOLUTION_LABELS = dict(RESOLUTIONS.values())

HELP = """Digite o que a cliente perguntou ou pediu, numa frase. Comandos:
  /fatos     mostra de novo os fatos do atendimento
  /conversa  mostra a conversa da cliente com o app, mensagem a mensagem
  /encerrar  registra o desfecho e encerra o caso
  /retomar   repete uma ação aprovada que não terminou
  /util      avalia a última fala sugerida como útil
  /nao-util  avalia a última fala sugerida como não útil
  /ajuda     mostra esta ajuda
  /sair      sai sem encerrar (o atendimento fica salvo)"""

STALLED_NOTICE = (
    "Há uma ação aprovada sem confirmação do banco. Digite /retomar para tentar de novo: "
    "ela repete a mesma chave, e o banco não executa duas vezes."
)

# None é o fim da entrada (Ctrl-D).
type Ask = Callable[[str], Awaitable[str | None]]
type Show = Callable[[str], None]


def format_facts(handoff: Handoff, customer: Customer, payment: Payment, summary: HandoffSummary | None) -> str:
    """Os fatos do caso, separados pela audiência que pode ouvi-los.

    A conversa com o app vem resumida. Sem resumo, ela vem inteira: o gerente
    nunca abre o caso sem saber o que a cliente já ouviu.
    """
    c, p = customer.for_customer, payment.for_customer
    lines = [
        f"Atendimento {handoff.id}",
        "",
        "Pode ser dito à cliente:",
        f"  Cliente: {c.name} (conta {'ativa' if c.account_status == 'active' else 'bloqueada'})",
        f"  PIX de {format_brl(p.amount_cents)} para {p.recipient_name}, em {format_dt(p.paid_at)}",
        f"  Situação: {p.status_label}",
    ]
    if p.review_deadline is not None:
        lines.append(f"  Prazo da análise: {format_dt(p.review_deadline)}")
    lines += [
        "",
        "Só para o gerente:",
        f"  Segmento: {customer.for_manager.segment}, cliente desde {customer.for_manager.customer_since:%d/%m/%Y}",
        f"  Estado da transação: {payment.for_manager.status}",
    ]
    if payment.for_manager.hold_reason is not None:
        lines.append(f"  Motivo da retenção: {payment.for_manager.hold_reason}")
    if summary is None:
        return "\n".join([*lines, "", format_conversation(handoff)])
    lines += ["", "Resumo da conversa com o app (/conversa mostra a conversa inteira):", "  A cliente disse:"]
    lines += [f"    - {item}" for item in summary.customer_said]
    lines.append("  O app já informou:")
    lines += [f"    - {item}" for item in summary.app_told] or ["    - nada"]
    return "\n".join(lines)


def format_conversation(handoff: Handoff) -> str:
    lines = [f"Conversa com o app ({len(handoff.for_customer.messages)} mensagens):"]
    for m in handoff.for_customer.messages:
        author = "Cliente" if m.author == "customer" else "App"
        lines.append(f"  [{m.sent_at:%H:%M}] {author}: {m.text}")
    return "\n".join(lines)


def format_round(state: CaseState, *, after_approval: bool = False) -> str:
    """O resultado de uma rodada: a fala sugerida, as fontes, o aviso e o briefing.

    Depois da resposta a uma aprovação, só o aviso: a fala e as fontes da
    proposta continuam no estado, mas o gerente acabou de vê-las.
    """
    lines: list[str] = []
    status_change = state.get("status_change")
    if status_change:
        lines.append(f"Atenção: {status_change}")
    if after_approval:
        if notice := state.get("notice"):
            lines.append(f"Aviso: {notice}")
        return "\n".join(lines)
    guidance = state.get("guidance", ())
    reply = state.get("reply")
    if reply is not None:
        source = "texto fixo" if reply.source == "fixed" else "assistente"
        lines += [f"Fala sugerida ({source}):", f"  {reply.text}"]
        if reply.citations:
            # Só chega aqui citação que o verificador aceitou: todas estão
            # entre os trechos da cliente desta rodada.
            titles = {p.id: p.title for p in _passages(g.for_customer.passages for g in guidance)}
            lines.append("  Fontes: " + "; ".join(f"{c} ({titles[c]})" for c in reply.citations))
    notice = state.get("notice")
    if notice:
        lines.append(f"Aviso: {notice}")
    lines += format_guidance(guidance)
    return "\n".join(lines)


def format_guidance(guidance: Sequence[Guidance]) -> list[str]:
    """O que a base trouxe na rodada, separado pela audiência que pode ouvir."""
    for_customer = _passages(g.for_customer.passages for g in guidance)
    for_manager = _passages(g.for_manager.passages for g in guidance)
    if not for_customer and not for_manager:
        return []
    lines = ["", "Da base de conhecimento:"]
    if for_customer:
        lines.append("  Pode ser dito à cliente:")
        lines += [f"    [{p.id}] {p.title}" for p in for_customer]
    if for_manager:
        lines.append("  Só para o gerente:")
        lines += [f"    [{p.id}] {p.title}: {p.text}" for p in for_manager]
    return lines


def _passages(sections: Iterable[Sequence[Passage]]) -> list[Passage]:
    """Os trechos na ordem em que vieram, sem repetir o que duas buscas trouxeram."""
    seen: dict[str, Passage] = {}
    for passages in sections:
        for p in passages:
            seen.setdefault(p.id, p)
    return list(seen.values())


def format_proposal(proposal: Proposal, payment: Payment) -> str:
    match proposal:
        case CancelProposal():
            p = payment.for_customer
            return f"Proposta: cancelar o PIX de {format_brl(p.amount_cents)} para {p.recipient_name}."
        case RecordProposal():
            label = RESOLUTION_LABELS[proposal.resolution]
            return f"Proposta: encerrar o atendimento com o desfecho {label}.\n  Notas: {proposal.notes}"


def closes_case(state: CaseState) -> bool:
    match state.get("result"):
        case RecordResult(outcome="recorded" | "case_closed") | CancelResult(outcome="case_closed"):
            return True
    return False


@dataclass
class Session:
    graph: CaseGraph
    deps: Deps
    case_id: CaseID
    ask: Ask
    show: Show
    # A última fala sugerida e o span da rodada que a sugeriu, para o
    # feedback do gerente ficar ligado a ela no trace.
    _last_reply: tuple[SpanContext, SuggestedReply] | None = field(default=None, init=False)
    _rated: bool = field(default=False, init=False)

    async def run(self) -> None:
        """Abre o atendimento, ou retoma de onde parou, e conversa até /sair."""
        if await self._resume_pending():
            return
        # A abertura não pega BankError: um caso que não existe encerra o CLI.
        out = await self._invoke(round_input(self.case_id), "open")
        self.show(format_facts(out["handoff"], out["customer"], out["payment"], out.get("summary")))
        if out["handoff"].for_manager.status == "closed":
            self.show("\nEste atendimento já está encerrado.")
            return
        self.show(f"\n{HELP}")
        while (line := await self.ask("\n> ")) is not None:
            text = line.strip()
            if text == "/sair":
                return
            if text and await self._handle(text):
                return

    async def _handle(self, text: str) -> bool:
        """Trata uma linha do gerente. Devolve True quando o caso foi encerrado."""
        stalled = await self._stalled()
        # Uma rodada nova descartaria a ação aprovada sem saber se ela rodou.
        if stalled and text != "/retomar":
            self.show(STALLED_NOTICE)
            return False
        match text:
            case "/ajuda":
                self.show(HELP)
            case "/fatos":
                # Uma rodada vazia relê a transação: o antifraude pode tê-la
                # liberado depois da última fala, e o checkpoint mostraria a velha.
                try:
                    out = await self._invoke(round_input(self.case_id), "refresh")
                except BankError as err:
                    self.show(f"erro: {err}")
                    return False
                if status_change := out.get("status_change"):
                    self.show(f"Atenção: {status_change}")
                self.show(format_facts(out["handoff"], out["customer"], out["payment"], out.get("summary")))
            case "/conversa":
                # A conversa não muda no atendimento: vem do checkpoint, sem rodada.
                snapshot = await self.graph.aget_state(self._config)
                self.show(format_conversation(snapshot.values["handoff"]))
            case "/retomar":
                if not stalled:
                    self.show("Não há ação para retomar.")
                    return False
                return await self._step(None, "resume")
            case "/util" | "/nao-util":
                self._rate(useful=text == "/util")
            case "/encerrar":
                close = await self._ask_close()
                if close is not None:
                    return await self._step(round_input(self.case_id, close=close), "close")
            case _ if text.startswith("/"):
                self.show("Comando desconhecido. Digite /ajuda.")
            case _:
                return await self._step(round_input(self.case_id, utterance=text), "utterance")
        return False

    async def _resume_pending(self) -> bool:
        """Um atendimento interrompido volta para a pergunta em aberto, antes de qualquer fala."""
        snapshot = await self.graph.aget_state(self._config)
        if snapshot.interrupts:
            self.show("Este atendimento tem uma ação esperando a sua aprovação.")
            return await self._step(None, "resume")
        if _action_dropped(snapshot.next, snapshot.interrupts):
            self.show(STALLED_NOTICE)
        return False

    async def _step(self, graph_input: CaseState | None, kind: telemetry.RoundKind) -> bool:
        """Roda o grafo e, a cada pausa, pede a aprovação e retoma.

        Sem entrada, o LangGraph continua do ponto em que parou: a pergunta
        de aprovação pendente ou a ação que caiu no meio.
        """
        pending: CaseState | Command[bool] | None = graph_input
        while True:
            try:
                out = await self._invoke(pending, kind)
            except BankError as err:
                self.show(f"erro: {err}")
                if await self._stalled():
                    self.show(STALLED_NOTICE)
                return False
            if summary := format_round(out, after_approval=isinstance(pending, Command)):
                self.show(summary)
            interrupts = out.get("__interrupt__")
            if not interrupts:
                if closes_case(out):
                    self.show("Atendimento encerrado.")
                    return True
                return False
            self.show(format_proposal(interrupts[0].value, out["payment"]))
            answer = await self.ask("Aprovar? Digite sim para executar; qualquer outra resposta descarta: ")
            # Sempre True ou False: o LangGraph falha ao retomar com None.
            pending = Command(resume=(answer or "").strip().lower() in ("s", "sim"))
            kind = "resume"

    async def _invoke(self, graph_input: CaseState | Command[bool] | None, kind: telemetry.RoundKind) -> Any:
        """Uma execução do grafo, medida (ADR 0010).

        Any: o ainvoke tipa a saída como dict solto; ela é um CaseState mais o __interrupt__.
        """
        with telemetry.round_span(kind) as span:
            out: Any = await self.graph.ainvoke(graph_input, self._config, context=self.deps)
            telemetry.annotate_round(span, out)
        reply = out.get("reply")
        # Ao retomar uma aprovação, a fala da proposta continua no estado: a
        # avaliação fica com a rodada que a sugeriu.
        if reply is not None and (self._last_reply is None or self._last_reply[1] != reply):
            self._last_reply = (span.get_span_context(), reply)
            self._rated = False
        elif reply is None and kind in ("utterance", "close"):
            # A avaliação vale para a última rodada: sem isso, um /nao-util
            # depois de uma fala sem sugestão cairia na fala de antes.
            self._last_reply = None
        return out

    def _rate(self, *, useful: bool) -> None:
        """O feedback do gerente sobre a última fala sugerida, uma vez por fala."""
        if self._last_reply is None:
            self.show("A última rodada não sugeriu uma fala: não há o que avaliar.")
            return
        if self._rated:
            self.show("Esta fala já foi avaliada.")
            return
        span_context, reply = self._last_reply
        sent = telemetry.record_feedback(
            span_context, useful=useful, source=reply.source, prompt_version=reply.prompt_version
        )
        self._rated = True
        label = "útil" if useful else "não útil"
        suffix = "" if sent else " A telemetria está desligada: a avaliação não foi enviada."
        self.show(f"Avaliação registrada: {label}.{suffix}")

    async def _ask_close(self) -> CloseRequest | None:
        options = "  ".join(f"{key}) {label}" for key, (_, label) in RESOLUTIONS.items())
        choice = await self.ask(f"Desfecho? {options}: ")
        resolution = RESOLUTIONS.get((choice or "").strip())
        if resolution is None:
            self.show("Desfecho inválido. Nada foi registrado.")
            return None
        notes = await self.ask("Notas do atendimento: ")
        try:
            return CloseRequest(resolution=resolution[0], notes=(notes or "").strip())
        except ValidationError:
            self.show("As notas precisam ter de 1 a 2000 caracteres. Nada foi registrado.")
            return None

    async def _stalled(self) -> bool:
        """A ação aprovada caiu no meio: o grafo parou no nó act, sem pausa para aprovação."""
        snapshot = await self.graph.aget_state(self._config)
        return _action_dropped(snapshot.next, snapshot.interrupts)

    @property
    def _config(self) -> RunnableConfig:
        return thread_config(self.case_id)


def _action_dropped(next_nodes: tuple[str, ...], interrupts: tuple[object, ...]) -> bool:
    # Só o act tem efeito no banco. Uma rodada que caiu antes dele, numa
    # leitura ou no LLM, não deixa nada pela metade: a próxima a substitui.
    return "act" in next_nodes and not interrupts


def valid_utf8(text: str) -> str:
    """Descarta os bytes inválidos que o stdin deixou passar.

    O stdin do Python decodifica UTF-8 com surrogateescape: um byte inválido
    vira um surrogate solto, que nenhum codificador aceita depois e derruba o
    JSON da chamada ao modelo. Esse byte costuma ser metade de um acento que o
    terminal apagou pela metade, como no TTY do Docker; não há o que salvar.
    """
    return text.encode("utf-8", "surrogateescape").decode("utf-8", "ignore")


async def read_line(prompt: str) -> str | None:
    """Lê uma linha do terminal sem travar o loop de eventos.

    Uma thread daemon, e não asyncio.to_thread: com Ctrl-C, o asyncio.run
    esperaria a thread do executor, presa na leitura, até o gerente apertar Enter.
    E sys.stdin.readline(), e não input(): num terminal, o Python trava ao
    encerrar se uma thread daemon ainda está parada num input().
    """
    loop = asyncio.get_running_loop()
    future: asyncio.Future[str | None] = loop.create_future()

    def deliver(line: str | None) -> None:
        if not future.done():
            future.set_result(line)

    def read() -> None:
        raw = sys.stdin.readline()
        # Fim da entrada (Ctrl-D ou pipe fechado) chega como texto vazio.
        line = valid_utf8(raw.removesuffix("\n")) if raw else None
        loop.call_soon_threadsafe(deliver, line)

    print(prompt, end="", flush=True)

    threading.Thread(target=read, daemon=True).start()
    return await future


async def serve(case_id: CaseID, settings: Settings, ask: Ask = read_line, show: Show = print) -> None:
    settings.state_db.parent.mkdir(parents=True, exist_ok=True)
    async with BankClient.connect(settings) as bank, sqlite_checkpointer(settings.state_db) as checkpointer:
        # Sem chave, as etapas de LLM avisam que estão indisponíveis e o
        # atendimento segue com os fatos (ADR 0006).
        llm = ClaudeLLM.from_settings(settings) or NoLanguageModel()
        deps = Deps(bank=bank, classifier=llm, model=llm)
        await Session(build_graph(checkpointer), deps, case_id, ask, show).run()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="assistente", description=__doc__)
    parser.add_argument("case_id", help="id do atendimento aberto pelo gerente, como case_01")
    args = parser.parse_args(argv)
    shutdown_telemetry = telemetry.setup(version("assistente-agent"))
    try:
        settings = Settings.from_env()
        asyncio.run(serve(args.case_id, settings))
    except (ConfigError, BankError) as err:
        print(f"erro: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nAtendimento salvo. Abra de novo com o mesmo case_id para continuar.", file=sys.stderr)
        return 130
    finally:
        shutdown_telemetry()
    return 0


if __name__ == "__main__":
    sys.exit(main())
