"""Cliente das tools do servidor MCP, os sistemas do banco na POC."""

from collections.abc import AsyncIterator, Generator
from contextlib import asynccontextmanager
from typing import Any, Self
from uuid import UUID

import httpx2
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client
from mcp_types import TextContent
from pydantic import BaseModel, SecretStr, ValidationError

from assistant.config import Settings
from assistant.contract import (
    CancelResult,
    CaseID,
    CaseList,
    CaseNotes,
    CaseResolution,
    Customer,
    CustomerID,
    Guidance,
    GuidanceLimit,
    GuidanceQuery,
    Handoff,
    Payment,
    PaymentID,
    RecentPayments,
    RecordResult,
)

# A versão sem sessão nem initialize: cada requisição é independente, como no
# servidor, que roda sem estado.
PROTOCOL_VERSION = "2026-07-28"

# Texto fixado no contrato para recurso inexistente ou fora da carteira.
NOT_FOUND_TEXT = "não encontrado"


class BankError(Exception):
    """Base dos erros ao falar com o servidor MCP."""


class AuthError(BankError):
    """O servidor recusou o token do gerente."""


class UnavailableError(BankError):
    """O servidor MCP não respondeu."""


class NotFoundError(BankError):
    """Recurso inexistente ou fora da carteira: o servidor não distingue os dois."""


class ToolError(BankError):
    """A tool devolveu erro, como uma entrada fora do schema ou uma falha interna."""


class ContractError(BankError):
    """A resposta da tool não segue o contrato."""


class BearerAuth(httpx2.Auth):
    """Põe o token em cada requisição e anota se o servidor o recusou.

    A anotação existe porque o SDK transforma o 401 num erro genérico do
    JSON-RPC, sem o status HTTP.
    """

    def __init__(self, token: SecretStr) -> None:
        self._token = token
        self.rejected = False

    def auth_flow(self, request: httpx2.Request) -> Generator[httpx2.Request, httpx2.Response]:
        request.headers["Authorization"] = f"Bearer {self._token.get_secret_value()}"
        response = yield request
        if response.status_code == httpx2.codes.UNAUTHORIZED:
            self.rejected = True


class BankClient:
    """As tools do servidor MCP, com as respostas já validadas pelo contrato."""

    def __init__(self, client: Client) -> None:
        self._client = client

    @classmethod
    @asynccontextmanager
    async def connect(cls, settings: Settings) -> AsyncIterator[Self]:
        """Abre a conexão com o servidor MCP de settings.mcp_url."""
        auth = BearerAuth(settings.mcp_token)
        try:
            async with (
                httpx2.AsyncClient(auth=auth) as http,
                Client(
                    streamable_http_client(settings.mcp_url, http_client=http),
                    # Versão fixa, e não negociada: os dois lados são nossos e o
                    # e2e confere a versão. Negociando, um servidor antigo faria
                    # o cliente cair em silêncio para o protocolo com sessão.
                    mode=PROTOCOL_VERSION,
                    # O estado de uma transação muda a qualquer momento (o
                    # antifraude pode liberá-la), então nenhuma resposta é
                    # reaproveitada.
                    cache=None,
                ) as client,
            ):
                yield cls(client)
        except BaseExceptionGroup as group:
            raise _translate(_single_leaf(group), auth, settings.mcp_url) from None
        except MCPError as err:
            raise _translate(err, auth, settings.mcp_url) from None

    @property
    def protocol_version(self) -> str | None:
        """A versão do protocolo MCP em uso na conexão."""
        return self._client.session.protocol_version

    async def get_handoff(self, case_id: CaseID) -> Handoff:
        return await self._call("get_handoff", {"case_id": case_id}, Handoff)

    async def list_cases(self) -> CaseList:
        return await self._call("list_cases", {}, CaseList)

    async def get_customer(self, customer_id: CustomerID) -> Customer:
        return await self._call("get_customer", {"customer_id": customer_id}, Customer)

    async def get_payment(self, payment_id: PaymentID) -> Payment:
        return await self._call("get_payment", {"payment_id": payment_id}, Payment)

    async def list_recent_payments(self, customer_id: CustomerID, limit: int | None = None) -> RecentPayments:
        args: dict[str, Any] = {"customer_id": customer_id}
        if limit is not None:
            args["limit"] = limit
        return await self._call("list_recent_payments", args, RecentPayments)

    async def search_guidance(self, query: GuidanceQuery, limit: GuidanceLimit | None = None) -> Guidance:
        args: dict[str, Any] = {"query": query}
        if limit is not None:
            args["limit"] = limit
        return await self._call("search_guidance", args, Guidance)

    async def cancel_held_payment(self, case_id: CaseID, payment_id: PaymentID, idempotency_key: UUID) -> CancelResult:
        args = {"case_id": case_id, "payment_id": payment_id, "idempotency_key": str(idempotency_key)}
        return await self._call("cancel_held_payment", args, CancelResult)

    async def record_case(
        self, case_id: CaseID, outcome: CaseResolution, notes: CaseNotes, idempotency_key: UUID
    ) -> RecordResult:
        args = {"case_id": case_id, "outcome": outcome, "notes": notes, "idempotency_key": str(idempotency_key)}
        return await self._call("record_case", args, RecordResult)

    async def _call[M: BaseModel](self, tool: str, args: dict[str, Any], model: type[M]) -> M:
        result = await self._client.call_tool(tool, args)
        if result.is_error:
            text = " ".join(c.text for c in result.content if isinstance(c, TextContent))
            if text == NOT_FOUND_TEXT:
                raise NotFoundError(f"{tool}: {NOT_FOUND_TEXT}")
            raise ToolError(f"{tool}: {text}")
        try:
            return model.model_validate(result.structured_content)
        except ValidationError as err:
            raise ContractError(f"{tool}: resposta fora do contrato") from err


def _single_leaf(group: BaseExceptionGroup[BaseException]) -> BaseException:
    """Desembrulha o erro único que os task groups do SDK aninham em grupos.

    Com mais de um erro, devolve o grupo inteiro, para não esconder nenhum.
    """
    leaves: list[BaseException] = []
    pending: list[BaseException] = [group]
    while pending:
        exc = pending.pop()
        if isinstance(exc, BaseExceptionGroup):
            pending.extend(exc.exceptions)
        else:
            leaves.append(exc)
    return leaves[0] if len(leaves) == 1 else group


def _translate(exc: BaseException, auth: BearerAuth, url: str) -> BaseException:
    if auth.rejected:
        return AuthError(
            "o servidor recusou o token do gerente (inválido ou expirado); "
            "em desenvolvimento, gere outro com make dev-token"
        )
    if isinstance(exc, httpx2.ConnectError):
        return UnavailableError(f"servidor MCP indisponível em {url}")
    return exc
