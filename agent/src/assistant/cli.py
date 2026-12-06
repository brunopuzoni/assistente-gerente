"""Linha de comando: abre um atendimento pelo case_id e mostra os fatos do caso."""

import argparse
import asyncio
import sys
from datetime import datetime

from assistant.bank import BankClient, BankError
from assistant.config import ConfigError, Settings
from assistant.contract import Customer, Handoff, Payment


async def load_case(bank: BankClient, case_id: str) -> tuple[Handoff, Customer, Payment]:
    """Busca o caso e, pelos ids dele, a cliente e a transação."""
    handoff = await bank.get_handoff(case_id)
    customer = await bank.get_customer(handoff.for_manager.customer_id)
    payment = await bank.get_payment(handoff.for_manager.payment_id)
    return handoff, customer, payment


def format_facts(handoff: Handoff, customer: Customer, payment: Payment) -> str:
    """Os fatos do caso, separados pela audiência que pode ouvi-los."""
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
    lines += ["", f"Conversa com o app ({len(handoff.for_customer.messages)} mensagens):"]
    for m in handoff.for_customer.messages:
        author = "Cliente" if m.author == "customer" else "App"
        lines.append(f"  [{m.sent_at:%H:%M}] {author}: {m.text}")
    return "\n".join(lines)


def format_brl(cents: int) -> str:
    reais = f"{cents // 100:,}".replace(",", ".")
    return f"R$ {reais},{cents % 100:02d}"


def format_dt(dt: datetime) -> str:
    return f"{dt:%d/%m/%Y %H:%M}"


async def run(case_id: str, settings: Settings) -> str:
    async with BankClient.connect(settings) as bank:
        return format_facts(*await load_case(bank, case_id))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="assistente", description=__doc__)
    parser.add_argument("case_id", help="id do atendimento aberto pelo gerente, como case_01")
    args = parser.parse_args(argv)
    try:
        settings = Settings.from_env()
        print(asyncio.run(run(args.case_id, settings)))
    except (ConfigError, BankError) as err:
        print(f"erro: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
