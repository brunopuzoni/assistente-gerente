"""Configuração do agente, lida do ambiente."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from pydantic import SecretStr

DEFAULT_MCP_URL = "http://localhost:8080/mcp"
# .dev/ já é ignorado pelo git: o checkpoint guarda a conversa do atendimento.
DEFAULT_STATE_DB = Path(".dev/atendimentos.sqlite")

# O langsmith, dependência transitiva do langgraph, envia o estado do grafo a
# um serviço externo quando uma destas variáveis está ligada (ADR 0005).
TRACING_VARS = ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2")


class ConfigError(Exception):
    """Configuração ausente ou inválida."""


@dataclass(frozen=True)
class Settings:
    """O que o agente precisa para falar com o servidor MCP e guardar o atendimento."""

    mcp_url: str
    # SecretStr esconde o valor no repr e no str: um log ou traceback que
    # mostre as configurações não mostra o token.
    mcp_token: SecretStr
    state_db: Path = DEFAULT_STATE_DB

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Self:
        env = os.environ if env is None else env
        # O estado tem dados da cliente e o que só o gerente pode saber: com o
        # tracing ligado, tudo sairia do banco. Recusar é mais seguro do que
        # desligar por conta própria e o operador achar que está ligado.
        tracing = [name for name in TRACING_VARS if env.get(name, "").strip().lower() not in ("", "false", "0")]
        if tracing:
            raise ConfigError(
                f"desligue {', '.join(tracing)}: o tracing do LangSmith enviaria os dados do atendimento para fora"
            )
        token = env.get("MCP_TOKEN", "").strip()
        if not token:
            raise ConfigError(
                "defina MCP_TOKEN com o token do gerente "
                "(em desenvolvimento: export MCP_TOKEN=$(make dev-token SUB=G001))"
            )
        return cls(
            mcp_url=env.get("MCP_URL") or DEFAULT_MCP_URL,
            mcp_token=SecretStr(token),
            state_db=Path(env.get("AGENT_STATE_DB") or DEFAULT_STATE_DB),
        )
