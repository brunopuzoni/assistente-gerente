# AGENTS.md: agente (Python)

Regras específicas do agente. As regras gerais do projeto estão no [AGENTS.md da raiz](../AGENTS.md) e continuam valendo. As decisões do agente estão no [ADR 0005](../docs/adr/0005-agente-com-langgraph-sem-langchain.md) e no [ADR 0006](../docs/adr/0006-llm-por-etapa-atras-de-interfaces.md).

## Dependências

- **uv** para tudo: `uv add`, `uv run`, `uv.lock` versionado. Python 3.15.
- Dependências diretas hoje: o SDK oficial de MCP (`mcp`), o `httpx2` que ele usa por baixo, para pôr o token nas requisições, o `pydantic`, para validar as respostas contra o contrato, o `langgraph` com o `langgraph-checkpoint-sqlite` e o `aiosqlite`, para o grafo e o checkpoint em arquivo, e o SDK oficial da Anthropic (`anthropic`), para as etapas de LLM, e o SDK do OpenTelemetry com o exportador OTLP por HTTP (`opentelemetry-sdk` e `opentelemetry-exporter-otlp-proto-http`), para a telemetria ([ADR 0010](../docs/adr/0010-telemetria-com-opentelemetry.md)). Nada de LangChain no código: o `langchain-core` e o `langsmith` vêm só como dependências transitivas do `langgraph`, e o único import do `langchain_core` é o tipo `RunnableConfig`, que a API do LangGraph usa ([ADR 0005](../docs/adr/0005-agente-com-langgraph-sem-langchain.md)).
- A tela do gerente (`make ui`) usa o `streamlit`, num grupo opcional (`ui`): a CI e os testes locais o instalam, e a imagem Docker não.
- Uma dependência nova precisa de motivo, registrado no PR ou num ADR.

## Código

- **Checagens:** `make agent-lint` (ruff format, ruff check e mypy estrito) e `make agent-test` passam antes de todo commit.
- **Tipos em tudo.** O mypy roda em modo estrito, inclusive nos testes.
- **As respostas das tools passam pelos modelos de `contract.py`**, que espelham o [contrato](../docs/contrato-das-tools.md) e recusam campos desconhecidos. Um campo novo no servidor entra primeiro no contrato, depois no modelo.
- **A audiência está no tipo.** As seções `for_customer` derivam de `ForCustomer` e as `for_manager` de `ForManager`. Código que redige para a cliente recebe só `ForCustomer`.
- **O token nunca entra em prompt nem em log.** Ele fica num `SecretStr` e só sai dali no cabeçalho `Authorization`. O mesmo vale para a chave da Anthropic.
- **Prompts em `prompts.py`, com versão.** Mudou o texto de um prompt, sobe a versão: ela vai no log de cada chamada e separa os resultados da avaliação.
- **Erros do servidor viram os erros de `bank.py`** (`AuthError`, `NotFoundError`, `ToolError` etc.), com mensagens que podem ser mostradas ao gerente.

## Testes

- `pytest` com o plugin do anyio (`@pytest.mark.anyio`), porque o SDK de MCP usa cancel scopes do anyio.
- **Unitários contra o servidor fake** (`tests/fake_server.py`), no mesmo processo, que responde como o servidor Go. Nenhum teste chama um LLM de verdade: o fluxo usa os fakes de `tests/fakes.py`, e o `ClaudeLLM` roda o SDK real contra uma API falsa do `httpx2` (`tests/test_claude.py`).
- **e2e contra o servidor Go de verdade** (`tests/test_e2e.py`), com o banco do seed: `make agent-e2e` sobe um servidor descartável e roda esses testes. Sem o servidor, eles são pulados.
- **Avaliação com o Claude de verdade** (`evaluation/`, [ADR 0011](../docs/adr/0011-avaliacao-do-agente.md)): `make agent-eval`, sob demanda e fora da CI. As asserções dos cenários ficam em `evaluation/checks.py` e têm testes com os fakes (`tests/test_evaluation.py`). Mudou um prompt ou um modelo, rode a avaliação e versione o resultado de `evaluation/results/` junto com o `docs/avaliacao.md`.
