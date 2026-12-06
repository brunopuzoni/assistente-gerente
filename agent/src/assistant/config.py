"""Configuração do agente, lida do ambiente."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Self

from pydantic import SecretStr

DEFAULT_MCP_URL = "http://localhost:8080/mcp"


class ConfigError(Exception):
    """Configuração ausente ou inválida."""


@dataclass(frozen=True)
class Settings:
    """O que o agente precisa para falar com o servidor MCP."""

    mcp_url: str
    # SecretStr esconde o valor no repr e no str: um log ou traceback que
    # mostre as configurações não mostra o token.
    mcp_token: SecretStr

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Self:
        env = os.environ if env is None else env
        token = env.get("MCP_TOKEN", "").strip()
        if not token:
            raise ConfigError(
                "defina MCP_TOKEN com o token do gerente "
                "(em desenvolvimento: export MCP_TOKEN=$(make dev-token SUB=G001))"
            )
        return cls(mcp_url=env.get("MCP_URL") or DEFAULT_MCP_URL, mcp_token=SecretStr(token))
