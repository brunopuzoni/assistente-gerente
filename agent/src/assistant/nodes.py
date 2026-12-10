"""Os passos do atendimento, como funções comuns sobre o estado (ADR 0005).

Cada nó recebe o estado e as dependências e devolve só o que mudou. Nenhum
importa o LangGraph, exceto a aprovação, que pausa o grafo: trocar o grafo
por um loop próprio reaproveita todos os outros.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from langgraph.types import interrupt

from assistant.bank import BankClient
from assistant.contract import (
    CancelResult,
    CustomerID,
    ForCustomer,
    Guidance,
    GuidanceForCustomer,
    Payment,
    PaymentForCustomer,
    PaymentStatus,
    RecordResult,
)
from assistant.formatting import format_brl, format_dt
from assistant.llm import Intent, IntentClassifier, LanguageModel, LLMUnavailableError
from assistant.prompts import ANSWER_PROMPT_VERSION, REPLY_PROMPT_VERSION
from assistant.state import (
    CancelProposal,
    CaseState,
    RecordProposal,
    SuggestedReply,
    new_idempotency_key,
)
from assistant.verify import find_bad_citations, find_leaks, split_citations


class GraphStateError(RuntimeError):
    """Um nó rodou num estado em que o grafo nunca deveria levá-lo a rodar."""


@dataclass(frozen=True)
class Deps:
    """O que os nós usam e não vai para o checkpoint."""

    bank: BankClient
    classifier: IntentClassifier
    model: LanguageModel


# A resposta sobre o terceiro e a orientação de segurança são texto fixo, e
# não do LLM: dizem exatamente o que pode ser dito, sem margem para citar o
# destino (sigilo bancário e dever de não dar ciência, ADR 0001).
THIRD_PARTY_REPLY = (
    "Entendo que você queira saber o motivo. Por segurança e por sigilo, eu não tenho como "
    "compartilhar detalhes da análise nem informações sobre a conta de quem recebeu. "
    "O que posso confirmar é a situação do seu pagamento e o prazo da análise."
)
SAFETY_GUIDANCE = (
    "A decisão de manter ou cancelar é sua, e eu posso ajudar você a pensar nela. "
    "Antes de decidir, vale conferir os dados de quem recebeu, desconfiar de pressa ou de "
    "condições vantajosas demais e confirmar o prestador por um canal independente, "
    "como um telefone que você já tinha ou um endereço conhecido."
)

# A consulta fixa de cada intenção conhecida (ADR 0009). Escritas com o
# vocabulário da base e conferidas contra o servidor: a busca é lexical, e uma
# consulta com outras palavras para o mesmo assunto voltaria vazia.
GUIDANCE_QUERIES: dict[Intent, str] = {
    "deadline_question": "prazo da análise de segurança do PIX",
    "account_question": "o valor do PIX em análise não foi perdido e a conta não fica bloqueada",
    "third_party_question": "cliente insiste em saber o motivo da análise",
    "cancel_request": "antes de cancelar um PIX em análise",
}

REPHRASE_NOTICE = (
    "Não identifiquei o pedido. Reformule em uma frase o que a cliente perguntou ou pediu, "
    "por exemplo: o prazo da análise, a situação da conta, o motivo da retenção ou o cancelamento."
)
CLASSIFIER_DOWN_NOTICE = (
    "O assistente não conseguiu interpretar a fala agora. Siga pelos fatos do atendimento e tente de novo."
)
REPLY_DOWN_NOTICE = (
    "A fala sugerida está indisponível agora. Os fatos que podem ser ditos à cliente continuam no atendimento."
)
REJECTED_NOTICE = "Ação descartada. Nada foi alterado."
STATUS_CHANGE_NOTICE = (
    "A transação mudou durante o atendimento: estava {before} e agora está {now}. "
    "A conversa com o app é de antes dessa mudança."
)
GUIDANCE_NOT_FOUND_NOTICE = (
    "A base de conhecimento não tem trecho para esta pergunta. Confirme a regra antes de passá-la à cliente."
)
LEAK_NOTICE = (
    "A fala do assistente foi descartada pelo verificador de sigilo ({reasons}). "
    "No lugar dela, vai uma fala segura, só com os fatos do pagamento."
)

STATUS_FOR_MANAGER: dict[PaymentStatus, str] = {
    "held": "retida",
    "released": "liberada",
    "cancelled": "cancelada",
    "returned": "devolvida",
}


def start_round(state: CaseState) -> CaseState:
    """Zera a saída da rodada anterior, para uma fala velha não reaparecer."""
    return {
        "intent": None,
        "reply": None,
        "notice": None,
        "proposal": None,
        "approved": None,
        "result": None,
        "looked_up": (),
        "guidance": (),
        "status_change": None,
    }


async def load_case(state: CaseState, deps: Deps) -> CaseState:
    """Relê o caso e a transação em toda rodada, e carrega a cliente na primeira.

    A cliente não muda durante o atendimento. O caso muda: o gerente pode
    encerrá-lo na outra interface (o CLI e a tela dividem o checkpoint), e o
    checkpoint mostraria o caso aberto. A transação também: o antifraude pode
    liberá-la, e a fala e a proposta precisam do estado atual.
    """
    handoff = await deps.bank.get_handoff(state["case_id"])
    update: CaseState = {"handoff": handoff}
    if "customer" not in state:
        update["customer"] = await deps.bank.get_customer(handoff.for_manager.customer_id)
    payment = await deps.bank.get_payment(handoff.for_manager.payment_id)
    update["payment"] = payment
    before = state.get("payment")
    if before is not None and before.for_manager.status != payment.for_manager.status:
        update["status_change"] = STATUS_CHANGE_NOTICE.format(
            before=STATUS_FOR_MANAGER[before.for_manager.status], now=STATUS_FOR_MANAGER[payment.for_manager.status]
        )
    return update


async def summarize_handoff(state: CaseState, deps: Deps) -> CaseState:
    """Resume a conversa com o app. Sem o LLM, não há resumo e o CLI mostra a conversa."""
    try:
        return {"summary": await deps.model.summarize_handoff(state["handoff"].for_customer)}
    except LLMUnavailableError:
        return {}


async def classify(state: CaseState, deps: Deps) -> CaseState:
    utterance = _require(state.get("utterance"), "classify sem fala do gerente")
    try:
        return {"intent": await deps.classifier.classify(utterance, state["payment"].for_customer)}
    except LLMUnavailableError:
        return {"notice": CLASSIFIER_DOWN_NOTICE}


async def fetch_guidance(state: CaseState, deps: Deps) -> CaseState:
    """A consulta fixa da intenção, feita em código: determinística e testável.

    Um erro do banco sobe como nas outras leituras. A base está no mesmo
    servidor do caso, e um servidor fora do ar já pararia o load_case.
    """
    intent: Intent = _require(state.get("intent"), "fetch_guidance sem intenção")
    guidance = await deps.bank.search_guidance(GUIDANCE_QUERIES[intent])
    return {"guidance": (guidance,)}


async def draft_reply(state: CaseState, deps: Deps) -> CaseState:
    """Pede ao LLM a fala sugerida, só com o que pode ser dito à cliente."""
    utterance = _require(state.get("utterance"), "draft_reply sem fala do gerente")
    facts = [*_customer_facts(state), *_guidance_facts(state.get("guidance", ()))]
    try:
        text = await deps.model.draft_reply(utterance, facts)
    except LLMUnavailableError:
        return {"notice": REPLY_DOWN_NOTICE}
    return {"reply": _llm_reply(text, REPLY_PROMPT_VERSION)}


def _llm_reply(raw: str, prompt_version: str) -> SuggestedReply:
    text, citations = split_citations(raw)
    return SuggestedReply(text=text, source="llm", prompt_version=prompt_version, citations=citations)


def _guidance_facts(guidance: Sequence[Guidance]) -> list[GuidanceForCustomer]:
    return [g.for_customer for g in guidance if g.for_customer.passages]


class CaseReader:
    """As leituras do passo com autonomia, presas à cliente do caso.

    Guarda as respostas inteiras que leu: o modelo recebe só a seção da
    cliente, e o verificador e o briefing precisam da do gerente.
    """

    def __init__(self, bank: BankClient, customer_id: CustomerID) -> None:
        self._bank = bank
        self._customer_id = customer_id
        self.payments: list[Payment] = []
        self.guidance: list[Guidance] = []

    async def recent_payments(self, limit: int) -> list[PaymentForCustomer]:
        recent = await self._bank.list_recent_payments(self._customer_id, limit)
        self.payments.extend(recent.payments)
        return [p.for_customer for p in recent.payments]

    async def search_guidance(self, query: str) -> GuidanceForCustomer:
        guidance = await self._bank.search_guidance(query)
        self.guidance.append(guidance)
        return guidance.for_customer


async def answer_question(state: CaseState, deps: Deps) -> CaseState:
    """O passo com autonomia: o LLM escolhe o que ler para responder (ADR 0005)."""
    utterance = _require(state.get("utterance"), "answer_question sem fala do gerente")
    reader = CaseReader(deps.bank, state["customer"].id)
    try:
        text = await deps.model.answer_question(utterance, _customer_facts(state), reader)
    except LLMUnavailableError:
        return {"notice": REPLY_DOWN_NOTICE}
    update: CaseState = {
        "reply": _llm_reply(text, ANSWER_PROMPT_VERSION),
        "looked_up": tuple(reader.payments),
        "guidance": tuple(reader.guidance),
    }
    # O modelo buscou uma regra e a base não tinha: o gerente precisa saber
    # que a fala não se apoia em nenhum trecho.
    if reader.guidance and not any(g.found for g in reader.guidance):
        update["notice"] = GUIDANCE_NOT_FOUND_NOTICE
    return update


def _customer_facts(state: CaseState) -> list[ForCustomer]:
    return [state["handoff"].for_customer, state["customer"].for_customer, state["payment"].for_customer]


def check_reply(state: CaseState) -> CaseState:
    """Barra a fala do LLM que diga o que só o gerente sabe (verify.py).

    O texto barrado não vai ao gerente: ele poderia lê-lo para a cliente.
    """
    reply = state.get("reply")
    if reply is None or reply.source == "fixed":
        return {}
    handoff, customer, payment = state["handoff"], state["customer"], state["payment"]
    payments = [payment, *state.get("looked_up", ())]
    guidance = state.get("guidance", ())
    leaks = find_leaks(
        reply.text,
        [
            handoff.for_manager,
            customer.for_manager,
            *(p.for_manager for p in payments),
            *(g.for_manager for g in guidance),
        ],
        [
            handoff.for_customer,
            customer.for_customer,
            *(p.for_customer for p in payments),
            *(g.for_customer for g in guidance),
        ],
    )
    citable = {p.id for g in guidance for p in g.for_customer.passages}
    leaks += find_bad_citations(reply.text, reply.citations, citable)
    if not leaks:
        return {}
    return {
        "reply": SuggestedReply(text=safe_reply(payment), source="fixed"),
        "notice": LEAK_NOTICE.format(reasons="; ".join(leaks)),
    }


def safe_reply(payment: Payment) -> str:
    """A fala que substitui uma fala barrada, montada só com fatos da cliente."""
    p = payment.for_customer
    status = p.status_label[:1].lower() + p.status_label[1:]
    text = f"Entendo a sua preocupação. O seu PIX de {format_brl(p.amount_cents)} para {p.recipient_name} está {status}"
    if p.review_deadline is not None:
        text += f", e a análise termina até {format_dt(p.review_deadline)}"
    return text + "."


def third_party_reply(state: CaseState) -> CaseState:
    return {"reply": SuggestedReply(text=THIRD_PARTY_REPLY, source="fixed")}


def ask_rephrase(state: CaseState) -> CaseState:
    return {"notice": REPHRASE_NOTICE}


def propose_cancel(state: CaseState) -> CaseState:
    """Orienta a cliente e, se a transação ainda está retida, propõe o cancelamento.

    Não chama o servidor: a proposta só existe no estado até o gerente
    aprovar. O servidor confere de novo, na escrita, se ainda está retida.
    """
    payment = state["payment"]
    guidance = SuggestedReply(text=SAFETY_GUIDANCE, source="fixed")
    if payment.for_manager.status != "held":
        status = STATUS_FOR_MANAGER[payment.for_manager.status]
        return {"reply": None, "notice": f"A transação não está mais retida: está {status}. Não há o que cancelar."}
    proposal = CancelProposal(payment_id=payment.id, idempotency_key=new_idempotency_key())
    return {"reply": guidance, "proposal": proposal}


def propose_record(state: CaseState) -> CaseState:
    close = _require(state.get("close"), "propose_record sem pedido de encerramento")
    proposal = RecordProposal(resolution=close.resolution, notes=close.notes, idempotency_key=new_idempotency_key())
    return {"proposal": proposal}


def approve(state: CaseState) -> CaseState:
    """Pausa o grafo até o gerente aprovar ou recusar a proposta.

    Ao retomar, o LangGraph roda este nó de novo desde a primeira linha. Por
    isso ele não tem efeito nenhum: só pergunta e devolve a resposta.
    """
    proposal = _require(state.get("proposal"), "approve sem proposta")
    answer = interrupt(proposal)
    # Só um True explícito aprova: qualquer outro valor de retomada recusa.
    approved = answer is True
    return {"approved": approved, "notice": None if approved else REJECTED_NOTICE}


async def act(state: CaseState, deps: Deps) -> CaseState:
    """Executa a ação aprovada, com a chave que nasceu com a proposta.

    Um erro de rede sobe sem ser tratado: o checkpoint fica parado neste nó,
    e retomar o grafo repete a chamada com a mesma chave.
    """
    proposal = _require(state.get("proposal"), "act sem proposta")
    # A aresta só traz aqui depois da aprovação. Conferir de novo custa uma
    # linha e impede um efeito sem aprovação se o grafo for mal montado.
    if state.get("approved") is not True:
        raise GraphStateError("act sem aprovação do gerente")
    match proposal:
        case CancelProposal():
            result: CancelResult | RecordResult = await deps.bank.cancel_held_payment(
                state["case_id"], proposal.payment_id, proposal.idempotency_key
            )
        case RecordProposal():
            result = await deps.bank.record_case(
                state["case_id"], proposal.resolution, proposal.notes, proposal.idempotency_key
            )
    return {"result": result, "notice": result_notice(result)}


def result_notice(result: CancelResult | RecordResult) -> str:
    """O resultado da ação em palavras, para o gerente."""
    match result:
        case CancelResult(outcome="cancelled"):
            text = "Transação cancelada."
        case CancelResult(outcome="not_held", current_status=status):
            text = f"Nada foi cancelado: a transação já não estava retida (está {STATUS_FOR_MANAGER[status]})."
        case CancelResult(outcome="over_limit"):
            text = "Nada foi cancelado: o valor está acima da sua alçada."
        case CancelResult(outcome="case_closed") | RecordResult(outcome="case_closed"):
            text = "Nada foi feito: o caso já está encerrado."
        case CancelResult(outcome="not_in_case"):
            text = "Nada foi cancelado: a transação não é a deste atendimento."
        case RecordResult(outcome="recorded"):
            text = "Atendimento registrado e caso encerrado."
    if result.replayed:
        text += " (Resultado de uma tentativa anterior com a mesma proposta.)"
    return text


def _require[T](value: T | None, problem: str) -> T:
    # Não é assert: um assert some com python -O, e estas checagens protegem
    # o fluxo, inclusive a de que nada roda sem aprovação.
    if value is None or value == "":
        raise GraphStateError(problem)
    return value
