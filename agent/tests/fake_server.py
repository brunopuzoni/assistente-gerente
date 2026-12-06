"""Servidor MCP fake, no mesmo processo, que responde como o servidor Go.

Os dados seguem os exemplos do contrato. Cada teste recebe uma cópia e pode
alterá-la para simular uma resposta fora do contrato.
"""

import copy
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent

HANDOFF: dict[str, Any] = {
    "id": "case_01",
    "for_customer": {
        "messages": [
            {"author": "customer", "sent_at": "2026-12-05T10:24:00-03:00", "text": "Meu PIX está em análise."},
            {"author": "app", "sent_at": "2026-12-05T10:25:00-03:00", "text": "A análise termina em até 72 horas."},
        ]
    },
    "for_manager": {
        "status": "open",
        "opened_at": "2026-12-05T10:36:00-03:00",
        "customer_id": "cus_01",
        "payment_id": "pay_01",
    },
}

CUSTOMER: dict[str, Any] = {
    "id": "cus_01",
    "for_customer": {"name": "Helena Duarte", "account_status": "active"},
    "for_manager": {"segment": "Varejo", "customer_since": "2014-03-10"},
}

HELD_PAYMENT: dict[str, Any] = {
    "id": "pay_01",
    "for_customer": {
        "amount_cents": 350000,
        "recipient_name": "Reformas Silva",
        "paid_at": "2026-12-05T09:36:00-03:00",
        "status_label": "Em análise",
        "review_deadline": "2026-12-08T09:36:00-03:00",
    },
    "for_manager": {"status": "held", "hold_reason": "Alertas registrados na conta de destino"},
}

RELEASED_PAYMENT: dict[str, Any] = {
    "id": "pay_02",
    "for_customer": {
        "amount_cents": 18000,
        "recipient_name": "Mercado Bom Preço",
        "paid_at": "2026-12-03T11:00:00-03:00",
        "status_label": "Concluída",
    },
    "for_manager": {"status": "released"},
}


class FakeData:
    """Os registros que o fake devolve, por id."""

    def __init__(self) -> None:
        self.cases = {"case_01": copy.deepcopy(HANDOFF)}
        self.customers = {"cus_01": copy.deepcopy(CUSTOMER)}
        self.payments = {"pay_01": copy.deepcopy(HELD_PAYMENT), "pay_02": copy.deepcopy(RELEASED_PAYMENT)}
        self.calls: list[tuple[str, dict[str, Any]]] = []


def build_server(data: FakeData) -> MCPServer:
    server = MCPServer("fake-assistente-gerente")

    @server.tool()
    def get_handoff(case_id: str) -> CallToolResult:
        data.calls.append(("get_handoff", {"case_id": case_id}))
        return _found(data.cases.get(case_id))

    @server.tool()
    def get_customer(customer_id: str) -> CallToolResult:
        data.calls.append(("get_customer", {"customer_id": customer_id}))
        return _found(data.customers.get(customer_id))

    @server.tool()
    def get_payment(payment_id: str) -> CallToolResult:
        data.calls.append(("get_payment", {"payment_id": payment_id}))
        return _found(data.payments.get(payment_id))

    @server.tool()
    def list_recent_payments(customer_id: str, limit: int = 5) -> CallToolResult:
        data.calls.append(("list_recent_payments", {"customer_id": customer_id, "limit": limit}))
        if customer_id not in data.customers:
            return _error("não encontrado")
        payments = list(data.payments.values())[:limit]
        return CallToolResult(content=[], structured_content={"customer_id": customer_id, "payments": payments})

    @server.tool()
    def broken() -> CallToolResult:
        return _error("falha interna ao consultar os dados; tente de novo")

    return server


def _found(record: dict[str, Any] | None) -> CallToolResult:
    if record is None:
        return _error("não encontrado")
    return CallToolResult(content=[], structured_content=record)


def _error(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)
