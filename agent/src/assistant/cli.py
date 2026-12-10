"""Linha de comando do gerente: abre um atendimento pelo case_id e conduz a conversa.

Cada linha digitada é uma rodada do grafo. Uma ação com efeito pausa o grafo,
e o CLI só segue depois que o gerente aprova ou descarta. O gerente troca de
atendimento sem sair: cada caso fica salvo no próprio checkpoint.
"""

import argparse
import asyncio
import sys
import threading
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from functools import partial
from importlib.metadata import version

from pydantic import TypeAdapter, ValidationError

from assistant import telemetry
from assistant.attendance import Attendance, Round, suggested_resolution
from assistant.bank import BankClient, BankError, NotFoundError
from assistant.claude import ClaudeLLM
from assistant.config import ConfigError, Settings
from assistant.contract import (
    CaseID,
    CaseList,
    CaseResolution,
    Customer,
    Guidance,
    Handoff,
    Passage,
    Payment,
)
from assistant.formatting import format_brl, format_dt
from assistant.graph import CaseGraph, build_graph, sqlite_checkpointer
from assistant.llm import HandoffSummary, NoLanguageModel
from assistant.nodes import Deps
from assistant.state import CancelProposal, CaseState, CloseRequest, Proposal, RecordProposal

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
  /casos     lista os casos da sua carteira
  /caso ID   abre outro caso, como /caso case_03 (o atual fica salvo)
  /ajuda     mostra esta ajuda
  /sair      sai sem encerrar (o atendimento fica salvo)"""

NEXT_CASE_HINT = "Veja a fila com /casos, abra outro com /caso ID ou saia com /sair."
CLOSED_NOTICE = f"Este atendimento está encerrado. {NEXT_CASE_HINT}"

CLOSE_AFTER_CANCEL_HINT = (
    "Quando terminar a conversa, encerre com /encerrar: o desfecho pagamento cancelado já vem sugerido."
)

CASE_STATUS_LABELS = {"open": "aberto", "closed": "encerrado"}

_case_id = TypeAdapter(CaseID)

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


def format_queue(queue: CaseList, current: CaseID) -> str:
    if not queue.cases:
        return "Não há casos na sua carteira."
    lines = ["Casos da sua carteira, do encaminhado há mais tempo para o mais recente:"]
    for c in queue.cases:
        m = c.for_manager
        marker = "  ← atual" if c.id == current else ""
        lines.append(
            f"  {c.id}  {m.customer_name}, {format_brl(m.amount_cents)}, "
            f"encaminhado em {format_dt(m.opened_at)}, {CASE_STATUS_LABELS[m.status]}{marker}"
        )
    return "\n".join(lines)


def format_proposal(proposal: Proposal, payment: Payment) -> str:
    match proposal:
        case CancelProposal():
            p = payment.for_customer
            return f"Proposta: cancelar o PIX de {format_brl(p.amount_cents)} para {p.recipient_name}."
        case RecordProposal():
            label = RESOLUTION_LABELS[proposal.resolution]
            return f"Proposta: encerrar o atendimento com o desfecho {label}.\n  Notas: {proposal.notes}"


@dataclass
class Session:
    graph: CaseGraph
    deps: Deps
    # O caso aberto agora; muda com /caso.
    case_id: CaseID
    ask: Ask
    show: Show
    attendance: Attendance = field(init=False)
    # O caso aberto foi encerrado: só sobram a fila, a troca de caso e a saída.
    closed: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        # O CLI guarda o atendimento enquanto o caso estiver aberto: a última
        # fala sugerida fica nele entre uma linha e outra.
        self.attendance = Attendance(self.graph, self.deps, self.case_id)

    async def run(self) -> None:
        """Abre o atendimento, ou retoma de onde parou, e conversa até /sair."""
        # A primeira abertura não pega BankError: um caso que não existe encerra o CLI.
        await self._open()
        self.show(f"\n{HELP}")
        while (line := await self.ask("\n> ")) is not None:
            text = line.strip()
            if text == "/sair":
                return
            if text:
                await self._handle(text)

    async def _open(self) -> None:
        """Abre o caso de self.attendance, ou o retoma de onde parou."""
        self.closed = await self._resume_pending()
        if self.closed:
            return
        if await self.attendance.stalled():
            # A abertura é uma rodada nova e descartaria a ação caída: os
            # fatos vêm do checkpoint, e o gerente retoma antes de seguir.
            self.show(_facts(await self.attendance.state()))
            self.show(STALLED_NOTICE)
            return
        out = await self.attendance.open()
        self.show(_facts(out.state))
        if out.read_only:
            self.closed = True
            self.show(f"\nEste atendimento já está encerrado. {NEXT_CASE_HINT}")

    async def _handle(self, text: str) -> None:
        """Trata uma linha do gerente."""
        # Trocar de caso não é uma rodada: vale com o caso encerrado ou com
        # uma ação caída, que fica salva no checkpoint até o gerente voltar.
        if text == "/casos":
            await self._list_cases()
            return
        if text == "/caso" or text.startswith("/caso "):
            await self._switch(text.removeprefix("/caso").strip())
            return
        if self.closed:
            self.show(HELP if text == "/ajuda" else CLOSED_NOTICE)
            return
        stalled = await self.attendance.stalled()
        if stalled and text != "/retomar":
            self.show(STALLED_NOTICE)
            return
        match text:
            case "/ajuda":
                self.show(HELP)
            case "/fatos":
                try:
                    out = await self.attendance.refresh()
                except BankError as err:
                    self.show(f"erro: {err}")
                    return
                if status_change := out.state.get("status_change"):
                    self.show(f"Atenção: {status_change}")
                self.show(_facts(out.state))
                if out.read_only:
                    self.closed = True
                    self.show(f"\nEste atendimento já está encerrado. {NEXT_CASE_HINT}")
            case "/conversa":
                self.show(format_conversation(await self.attendance.conversation()))
            case "/retomar":
                if not stalled:
                    self.show("Não há ação para retomar.")
                    return
                self.closed = await self._step(self.attendance.resume)
            case "/util" | "/nao-util":
                self._rate(useful=text == "/util")
            case "/encerrar":
                close = await self._ask_close()
                if close is not None:
                    self.closed = await self._step(partial(self.attendance.close, close))
            case _ if text.startswith("/"):
                self.show("Comando desconhecido. Digite /ajuda.")
            case _:
                self.closed = await self._step(partial(self.attendance.say, text))

    async def _list_cases(self) -> None:
        try:
            queue = await self.deps.bank.list_cases()
        except BankError as err:
            self.show(f"erro: {err}")
            return
        self.show(format_queue(queue, self.case_id))

    async def _switch(self, raw: str) -> None:
        """Abre outro caso. Se ele não abrir, o gerente continua no atual."""
        try:
            case_id = _case_id.validate_python(raw)
        except ValidationError:
            self.show("Informe o caso assim: /caso case_03. A fila está em /casos.")
            return
        if case_id == self.case_id:
            self.show(f"O caso {case_id} já está aberto.")
            return
        current = (self.case_id, self.attendance, self.closed)
        self.case_id, self.attendance = case_id, Attendance(self.graph, self.deps, case_id)
        try:
            await self._open()
        except BankError as err:
            # O servidor responde igual a um caso inexistente e a um de outra carteira.
            problem = (
                f"Não achamos o caso {case_id} na sua carteira" if isinstance(err, NotFoundError) else f"erro: {err}"
            )
            self.case_id, self.attendance, self.closed = current
            self.show(f"{problem}. Você continua no caso {self.case_id}.")

    async def _resume_pending(self) -> bool:
        """Um atendimento interrompido volta para a pergunta em aberto, antes de qualquer fala."""
        if (await self.attendance.pending()).proposal is None:
            return False
        self.show("Este atendimento tem uma ação esperando a sua aprovação.")
        return await self._step(self.attendance.resume)

    async def _step(self, run: Callable[[], Awaitable[Round]]) -> bool:
        """Roda uma rodada e, a cada pausa, pede a aprovação e retoma."""
        after_approval = False
        while True:
            try:
                out = await run()
            except BankError as err:
                self.show(f"erro: {err}")
                if await self.attendance.stalled():
                    self.show(STALLED_NOTICE)
                return False
            if out.read_only:
                # Encerrado na tela entre uma linha e outra: a rodada só leu os fatos.
                self.show(f"Este atendimento já está encerrado. {NEXT_CASE_HINT}")
                return True
            if summary := format_round(out.state, after_approval=after_approval):
                self.show(summary)
            if after_approval and not out.ended and suggested_resolution(out.state) is not None:
                self.show(CLOSE_AFTER_CANCEL_HINT)
            if out.proposal is None:
                if out.ended:
                    self.show(f"Atendimento encerrado. {NEXT_CASE_HINT}")
                    return True
                return False
            self.show(format_proposal(out.proposal, out.state["payment"]))
            answer = await self.ask("Aprovar? Digite sim para executar; qualquer outra resposta descarta: ")
            run = partial(self.attendance.answer, approve=(answer or "").strip().lower() in ("s", "sim"))
            after_approval = True

    def _rate(self, *, useful: bool) -> None:
        match self.attendance.rate(useful=useful):
            case "no_reply":
                self.show("A última rodada não sugeriu uma fala: não há o que avaliar.")
            case "already_rated":
                self.show("Esta fala já foi avaliada.")
            case rating:
                label = "útil" if useful else "não útil"
                suffix = "" if rating == "sent" else " A telemetria está desligada: a avaliação não foi enviada."
                self.show(f"Avaliação registrada: {label}.{suffix}")

    async def _ask_close(self) -> CloseRequest | None:
        options = "  ".join(f"{key}) {label}" for key, (_, label) in RESOLUTIONS.items())
        suggested = _resolution_key(suggested_resolution(await self.attendance.state()))
        hint = f" (Enter para {suggested})" if suggested else ""
        choice = (await self.ask(f"Desfecho? {options}{hint}: ") or "").strip() or suggested
        resolution = RESOLUTIONS.get(choice or "")
        if resolution is None:
            self.show("Desfecho inválido. Nada foi registrado.")
            return None
        notes = await self.ask("Notas do atendimento: ")
        try:
            return CloseRequest(resolution=resolution[0], notes=(notes or "").strip())
        except ValidationError:
            self.show("As notas precisam ter de 1 a 2000 caracteres. Nada foi registrado.")
            return None


def _resolution_key(resolution: CaseResolution | None) -> str | None:
    return next((key for key, (value, _) in RESOLUTIONS.items() if value == resolution), None)


def _facts(state: CaseState) -> str:
    return format_facts(state["handoff"], state["customer"], state["payment"], state.get("summary"))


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
