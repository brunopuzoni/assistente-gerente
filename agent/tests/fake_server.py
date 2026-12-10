"""Servidor MCP fake, no mesmo processo, que responde como o servidor Go.

Os dados seguem os exemplos do contrato. Cada teste recebe uma cópia e pode
alterá-la para simular uma resposta fora do contrato ou uma mudança de estado,
como o antifraude liberando a transação.

As tools com efeito seguem a ordem das pré-condições e a idempotência do
contrato, sem a auditoria nem a transação do banco: o que o agente precisa
conferir é o resultado que recebe.
"""

import copy
from collections.abc import Callable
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

# Trechos da base, com a audiência como o servidor a guarda. Os restritos não
# estão aqui: o servidor os filtra na consulta, e o agente nunca os vê.
GUIDANCE: list[dict[str, Any]] = [
    {
        "id": "gdn_prz01",
        "audience": "customer",
        "title": "Prazo da análise de segurança",
        "text": "A análise de segurança de um PIX termina em até 72 horas a partir do pagamento.",
    },
    {
        "id": "gdn_prz02",
        "audience": "manager",
        "title": "O gerente não antecipa a análise",
        "text": "O gerente não tem como antecipar a análise de segurança. Não prometa que termina antes do prazo.",
    },
    {
        "id": "gdn_can05",
        "audience": "customer",
        "title": "Antes de cancelar um pagamento",
        "text": "Antes de cancelar, vale pensar no que o pagamento resolve e confirmar os dados do prestador.",
    },
    {
        "id": "gdn_can02",
        "audience": "manager",
        "title": "Quem decide o cancelamento",
        "text": "Manter ou cancelar o PIX retido é decisão da cliente. O gerente orienta, mas não decide por ela.",
    },
    {
        "id": "gdn_med01",
        "audience": "customer",
        "title": "Devolução pelo MED",
        "text": "Quem foi vítima de golpe pode pedir a devolução de um PIX pelo app em até 80 dias.",
    },
]


class FakeData:
    """Os registros que o fake devolve, por id."""

    def __init__(self) -> None:
        self.cases = {"case_01": copy.deepcopy(HANDOFF)}
        self.customers = {"cus_01": copy.deepcopy(CUSTOMER)}
        self.payments = {"pay_01": copy.deepcopy(HELD_PAYMENT), "pay_02": copy.deepcopy(RELEASED_PAYMENT)}
        self.guidance = copy.deepcopy(GUIDANCE)
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.limit_cents = 1_000_000
        # Tools que respondem com erro interno, para testar a tradução do erro.
        self.broken: set[str] = set()
        # Chave de idempotência -> (entrada, resultado da primeira execução).
        self.keys: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}

    def add_second_case(self) -> None:
        """Um segundo caso na carteira, encaminhado depois do case_01, para os testes da troca de caso."""
        handoff = copy.deepcopy(HANDOFF)
        handoff["id"] = "case_03"
        handoff["for_manager"].update(opened_at="2026-12-05T15:00:00-03:00", customer_id="cus_03", payment_id="pay_05")
        customer = copy.deepcopy(CUSTOMER)
        customer["id"] = "cus_03"
        customer["for_customer"]["name"] = "Marina Costa"
        payment = copy.deepcopy(HELD_PAYMENT)
        payment["id"] = "pay_05"
        payment["for_customer"].update(amount_cents=420000, recipient_name="Clínica Veterinária Patas")
        self.cases["case_03"], self.customers["cus_03"], self.payments["pay_05"] = handoff, customer, payment

    def effects(self, tool: str) -> list[dict[str, Any]]:
        """As chamadas a uma tool com efeito, na ordem em que chegaram."""
        return [args for name, args in self.calls if name == tool]


def build_server(data: FakeData) -> MCPServer:
    server = MCPServer("fake-assistente-gerente")

    @server.tool()
    def get_handoff(case_id: str) -> CallToolResult:
        data.calls.append(("get_handoff", {"case_id": case_id}))
        return _found(data.cases.get(case_id))

    @server.tool()
    def list_cases() -> CallToolResult:
        data.calls.append(("list_cases", {}))
        cases = [
            {
                "id": case["id"],
                "for_manager": {
                    "status": case["for_manager"]["status"],
                    "opened_at": case["for_manager"]["opened_at"],
                    "customer_name": data.customers[case["for_manager"]["customer_id"]]["for_customer"]["name"],
                    "amount_cents": data.payments[case["for_manager"]["payment_id"]]["for_customer"]["amount_cents"],
                },
            }
            for case in sorted(data.cases.values(), key=lambda c: c["for_manager"]["opened_at"])
        ]
        return CallToolResult(content=[], structured_content={"cases": cases})

    @server.tool()
    def get_customer(customer_id: str) -> CallToolResult:
        data.calls.append(("get_customer", {"customer_id": customer_id}))
        return _found(data.customers.get(customer_id))

    @server.tool()
    def get_payment(payment_id: str) -> CallToolResult:
        data.calls.append(("get_payment", {"payment_id": payment_id}))
        if "get_payment" in data.broken:
            return _error("falha interna ao consultar os dados; tente de novo")
        return _found(data.payments.get(payment_id))

    @server.tool()
    def list_recent_payments(customer_id: str, limit: int = 5) -> CallToolResult:
        data.calls.append(("list_recent_payments", {"customer_id": customer_id, "limit": limit}))
        if customer_id not in data.customers:
            return _error("não encontrado")
        payments = list(data.payments.values())[:limit]
        return CallToolResult(content=[], structured_content={"customer_id": customer_id, "payments": payments})

    @server.tool()
    def search_guidance(query: str, limit: int = 5) -> CallToolResult:
        """Um trecho entra se tiver uma palavra da pergunta com 4 letras ou mais.

        Não imita o BM25: o ranking é a ordem da lista. O que o agente precisa
        conferir é o formato da resposta e a separação por audiência.
        """
        data.calls.append(("search_guidance", {"query": query, "limit": limit}))
        if "search_guidance" in data.broken:
            return _error("falha interna ao consultar os dados; tente de novo")
        terms = {t for t in query.casefold().split() if len(t) >= 4}
        hits = [p for p in data.guidance if terms & set(p["text"].casefold().replace(".", "").split())][:limit]
        sections: dict[str, list[dict[str, Any]]] = {"customer": [], "manager": []}
        for rank, p in enumerate(hits, start=1):
            sections[p["audience"]].append({"id": p["id"], "title": p["title"], "text": p["text"], "rank": rank})
        return CallToolResult(
            content=[],
            structured_content={
                "found": bool(hits),
                "for_customer": {"passages": sections["customer"]},
                "for_manager": {"passages": sections["manager"]},
            },
        )

    @server.tool()
    def cancel_held_payment(case_id: str, payment_id: str, idempotency_key: str) -> CallToolResult:
        args = {"case_id": case_id, "payment_id": payment_id, "idempotency_key": idempotency_key}
        data.calls.append(("cancel_held_payment", args))
        case, payment = data.cases.get(case_id), data.payments.get(payment_id)
        if case is None or payment is None:
            return _error("não encontrado")

        def apply() -> dict[str, Any]:
            status = payment["for_manager"]["status"]
            if case["for_manager"]["status"] == "closed":
                return {"outcome": "case_closed", "current_status": status}
            if case["for_manager"]["payment_id"] != payment_id:
                return {"outcome": "not_in_case", "current_status": status}
            if payment["for_customer"]["amount_cents"] > data.limit_cents:
                return {"outcome": "over_limit", "current_status": status}
            if status != "held":
                return {"outcome": "not_held", "current_status": status}
            payment["for_manager"] = {"status": "cancelled"}
            payment["for_customer"]["status_label"] = "Cancelada"
            payment["for_customer"].pop("review_deadline", None)
            return {"outcome": "cancelled", "current_status": "cancelled"}

        return _effect(data, "cancel_held_payment", args, apply)

    @server.tool()
    def record_case(case_id: str, outcome: str, notes: str, idempotency_key: str) -> CallToolResult:
        args = {"case_id": case_id, "outcome": outcome, "notes": notes, "idempotency_key": idempotency_key}
        data.calls.append(("record_case", args))
        case = data.cases.get(case_id)
        if case is None:
            return _error("não encontrado")

        def apply() -> dict[str, Any]:
            if case["for_manager"]["status"] == "closed":
                return {"outcome": "case_closed"}
            case["for_manager"]["status"] = "closed"
            return {"outcome": "recorded"}

        return _effect(data, "record_case", args, apply)

    return server


def _effect(data: FakeData, tool: str, args: dict[str, Any], apply: Callable[[], dict[str, Any]]) -> CallToolResult:
    """A chave é buscada antes das pré-condições, como no servidor Go."""
    key = args["idempotency_key"]
    entry = {"tool": tool, **args}
    if key in data.keys:
        first_entry, first_result = data.keys[key]
        if first_entry != entry:
            return _error("chave de idempotência já usada com outra entrada")
        return CallToolResult(content=[], structured_content={**first_result, "replayed": True})
    result = apply()
    data.keys[key] = (entry, result)
    return CallToolResult(content=[], structured_content={**result, "replayed": False})


def _found(record: dict[str, Any] | None) -> CallToolResult:
    if record is None:
        return _error("não encontrado")
    return CallToolResult(content=[], structured_content=record)


def _error(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)
