#!/usr/bin/env bash
# Sobe o servidor MCP com chaves e banco descartáveis e roda contra ele os
# testes e2e do agente. Usado pelo make agent-e2e e pela CI.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
work="$(mktemp -d)"
addr="127.0.0.1:${E2E_PORT:-18080}"
pid=""
cleanup() {
  if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; fi
  rm -rf "$work"
}
trap cleanup EXIT

cd "$root/mcp-server"
# Compilar antes de subir, para a espera abaixo medir só a partida do servidor.
go build -o "$work/mcp-server" ./cmd/mcp-server
go run ./cmd/devtoken keygen -out "$work" >/dev/null
go run ./cmd/devdb reset -db "$work/e2e.db" >/dev/null

MCP_ADDR="$addr" MCP_DB="$work/e2e.db" MCP_JWT_PUBLIC_KEY="$work/jwt.pub" \
  "$work/mcp-server" >"$work/server.log" 2>&1 &
pid=$!

for _ in $(seq 50); do
  curl -sf "http://$addr/healthz" >/dev/null && break
  sleep 0.2
done
if ! curl -sf "http://$addr/healthz" >/dev/null; then
  echo "o servidor MCP não subiu em $addr:" >&2
  cat "$work/server.log" >&2
  exit 1
fi

token() { go run ./cmd/devtoken token -key "$work/jwt.key" -sub "$1"; }
E2E_MCP_URL="http://$addr/mcp"
E2E_TOKEN_G001="$(token G001)"
E2E_TOKEN_G002="$(token G002)"
export E2E_MCP_URL E2E_TOKEN_G001 E2E_TOKEN_G002

cd "$root/agent"
if ! uv run pytest tests/test_e2e.py -v; then
  echo "--- log do servidor MCP ---" >&2
  cat "$work/server.log" >&2
  exit 1
fi
