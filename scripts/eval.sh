#!/usr/bin/env bash
# Compila o servidor MCP, o devdb e o devtoken, gera chaves descartáveis e roda a
# avaliação do agente. O próprio Python sobe e derruba o servidor, com um banco
# novo por cenário. Usado pelo make agent-eval; os argumentos vão para o
# evaluation.run (por exemplo --repetitions 1 ou --only prazo,cancelar).
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

cd "$root/mcp-server"
go build -o "$work/mcp-server" ./cmd/mcp-server
go build -o "$work/devdb" ./cmd/devdb
go build -o "$work/devtoken" ./cmd/devtoken
"$work/devtoken" keygen -out "$work" >/dev/null

EVAL_MCP_BIN="$work/mcp-server"
EVAL_DEVDB_BIN="$work/devdb"
EVAL_DEVTOKEN_BIN="$work/devtoken"
EVAL_WORK="$work"
EVAL_ADDR="127.0.0.1:${EVAL_PORT:-18090}"
export EVAL_MCP_BIN EVAL_DEVDB_BIN EVAL_DEVTOKEN_BIN EVAL_WORK EVAL_ADDR

cd "$root/agent"
uv run python -m evaluation.run "$@"
