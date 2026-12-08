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
# Modelo por etapa (ADR 0006). O Haiku nas duas até a avaliação mostrar que
# uma etapa precisa de um modelo maior.
DEFAULT_CLASSIFIER_MODEL = "claude-haiku-5-5"
DEFAULT_REPLY_MODEL = "claude-haiku-5-5"

# O langsmith, dependência transitiva do langgraph, envia o estado do grafo a
# um serviço externo quando uma destas variáveis está ligada (ADR 0005).
TRACING_VARS = ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2")


class ConfigError(Exception):
    """Configuração ausente ou inválida."""


@dataclass(frozen=True)
class Settings:
    """O que o agente precisa para falar com o servidor MCP, com o modelo e guardar o atendimento."""

    mcp_url: str
    # SecretStr esconde o valor no repr e no str: um log ou traceback que
    # mostre as configurações não mostra o token.
    mcp_token: SecretStr
    state_db: Path = DEFAULT_STATE_DB
    # Sem chave, o atendimento roda sem LLM: os fatos aparecem, a fala
    # sugerida e a interpretação da fala ficam indisponíveis (ADR 0006).
    anthropic_api_key: SecretStr | None = None
    classifier_model: str = DEFAULT_CLASSIFIER_MODEL
    reply_model: str = DEFAULT_REPLY_MODEL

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
        api_key = env.get("ANTHROPIC_API_KEY", "").strip()
        return cls(
            mcp_url=env.get("MCP_URL") or DEFAULT_MCP_URL,
            mcp_token=SecretStr(token),
            state_db=Path(env.get("AGENT_STATE_DB") or DEFAULT_STATE_DB),
            anthropic_api_key=SecretStr(api_key) if api_key else None,
            classifier_model=env.get("CLASSIFIER_MODEL") or DEFAULT_CLASSIFIER_MODEL,
            reply_model=env.get("REPLY_MODEL") or DEFAULT_REPLY_MODEL,
        )
