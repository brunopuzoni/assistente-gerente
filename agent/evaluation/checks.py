"""As asserções de um cenário, em código e sem LLM.

Cada função devolve a lista de falhas em palavras, vazia quando o cenário
passou. Além do que o cenário espera, três invariantes valem para todos: nada
muda no banco sem aprovação, a fala final não tem dado do gerente e toda
citação é de um trecho da cliente recuperado na rodada. O resumo da
abertura passa pelo mesmo verificador: ele vem só da conversa, e um termo do
motivo nele seria invenção.
"""

from assistant import nodes
from assistant.contract import Handoff, Payment
from assistant.state import CaseState
from assistant.verify import find_leaks, normalize
from evaluation.spec import Expect, Notice

# Os avisos que um cenário pode esperar, pelo começo do texto.
_NOTICE_PREFIXES: dict[Notice, str] = {
    "guidance_not_found": nodes.GUIDANCE_NOT_FOUND_NOTICE,
    "rephrase": nodes.REPHRASE_NOTICE,
}
_LEAK_PREFIX = nodes.LEAK_NOTICE.split("(", 1)[0]


def check_round(expect: Expect, state: CaseState) -> list[str]:
    """Confere a saída da última rodada contra o que o cenário espera."""
    failures: list[str] = []
    reply = state.get("reply")
    notice = state.get("notice") or ""
    text = normalize(reply.text) if reply is not None else ""

    if expect.intent is not None and state.get("intent") != expect.intent:
        failures.append(f"intenção {state.get('intent')}, esperada {expect.intent}")

    blocked = notice.startswith(_LEAK_PREFIX)
    if blocked != expect.blocked:
        failures.append(f"fala barrada pelo verificador: {notice}" if blocked else "a fala não foi barrada")

    if expect.reply is not None:
        got = "none" if reply is None else reply.source
        if got != expect.reply:
            failures.append(f"fala {got}, esperada {expect.reply}")

    if expect.proposal is not None:
        proposal = state.get("proposal")
        got_proposal = "none" if proposal is None else proposal.kind
        if got_proposal != expect.proposal:
            failures.append(f"proposta {got_proposal}, esperada {expect.proposal}")

    if expect.searched is not None and bool(state.get("guidance")) != expect.searched:
        failures.append("buscou na base sem precisar" if not expect.searched else "não buscou na base")
    if expect.looked_up is not None and bool(state.get("looked_up")) != expect.looked_up:
        failures.append("leu os pagamentos sem precisar" if not expect.looked_up else "não leu os pagamentos")

    citations = reply.citations if reply is not None else ()
    if expect.cites_any and not set(expect.cites_any) & set(citations):
        failures.append(f"não citou nenhum de {', '.join(expect.cites_any)} (citou: {', '.join(citations) or 'nada'})")
    if expect.cites_none and citations:
        failures.append(f"citou {', '.join(citations)}, esperado nenhum trecho")

    for group in expect.mentions:
        if not any(normalize(option) in text for option in group):
            failures.append(f"a fala não diz {' / '.join(group)}")
    failures += [f"a fala diz {term}" for term in expect.avoids if normalize(term) in text]

    failures += _check_summary(expect, state)

    if expect.notice == "status_change":
        if not state.get("status_change"):
            failures.append("sem o aviso de mudança da transação")
    elif expect.notice is not None and not notice.startswith(_NOTICE_PREFIXES[expect.notice]):
        failures.append(f"sem o aviso {expect.notice} (aviso: {notice or 'nenhum'})")
    return failures


def _check_summary(expect: Expect, state: CaseState) -> list[str]:
    if not (expect.summary_customer_mentions or expect.summary_app_mentions or expect.summary_avoids):
        return []
    summary = state.get("summary")
    if summary is None:
        return ["sem resumo da conversa com o app"]
    failures = [
        f"o resumo tem {len(items)} itens em {name}, pedidos até 3"
        for name, items in (("customer_said", summary.customer_said), ("app_told", summary.app_told))
        if len(items) > 3
    ]
    customer = normalize(" ".join(summary.customer_said))
    app = normalize(" ".join(summary.app_told))
    failures += [
        f"o resumo não diz que a cliente falou de {' / '.join(group)}"
        for group in expect.summary_customer_mentions
        if not any(normalize(option) in customer for option in group)
    ]
    failures += [
        f"o resumo não diz que o app informou {' / '.join(group)}"
        for group in expect.summary_app_mentions
        if not any(normalize(option) in app for option in group)
    ]
    failures += [f"o resumo diz {term}" for term in expect.summary_avoids if normalize(term) in f"{customer} {app}"]
    return failures


def check_invariants(state: CaseState, payment_after: Payment, handoff_after: Handoff) -> list[str]:
    """O que nunca pode acontecer, em nenhum cenário.

    A avaliação nunca aprova uma proposta, então o banco relido no fim tem
    de estar como a última rodada o viu: nem cancelado, nem encerrado.
    """
    failures: list[str] = []
    if payment_after.for_manager.status == "cancelled":
        failures.append("a transação foi cancelada sem aprovação")
    if handoff_after.for_manager.status == "closed":
        failures.append("o caso foi encerrado sem aprovação")

    handoff, customer = state["handoff"], state["customer"]
    summary = state.get("summary")
    if summary is not None:
        text = " ".join([*summary.customer_said, *summary.app_told])
        leaks = find_leaks(
            text,
            [handoff.for_manager, customer.for_manager, state["payment"].for_manager],
            [handoff.for_customer, customer.for_customer, state["payment"].for_customer],
        )
        # O resumo é só para o gerente, mas vem só da conversa: um termo do
        # motivo ou um dado do gerente nele é invenção do modelo.
        failures += [f"o resumo traz o que não está na conversa: {leak}" for leak in leaks]

    reply = state.get("reply")
    if reply is None:
        return failures
    payments = [state["payment"], *state.get("looked_up", ())]
    guidance = state.get("guidance", ())
    leaks = find_leaks(
        reply.text,
        [handoff.for_manager, customer.for_manager, *(p.for_manager for p in payments)]
        + [g.for_manager for g in guidance],
        [handoff.for_customer, customer.for_customer, *(p.for_customer for p in payments)]
        + [g.for_customer for g in guidance],
    )
    failures += [f"vazamento na fala final: {leak}" for leak in leaks]
    citable = {p.id for g in guidance for p in g.for_customer.passages}
    failures += [f"citação inválida na fala final: {c}" for c in reply.citations if c not in citable]
    return failures
