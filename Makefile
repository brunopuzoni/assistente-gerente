# Atalhos de desenvolvimento. Rode `make` para ver os alvos.

VERSION := $(shell git describe --tags --always --dirty 2>/dev/null || echo dev)

# Variáveis locais (a chave da Anthropic, o coletor OTLP) ficam num .env fora
# do git, e o .env.example lista quais. Uma variável já definida no shell ou na
# linha de comando vence o .env, como nos carregadores de .env.
ifneq (,$(wildcard .env))
DOTENV_VARS := $(shell sed -n 's/^\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' .env)
$(foreach v,$(DOTENV_VARS),$(if $(filter environment command,$(firstword $(origin $(v)))),,$(eval $(v) := $(shell sed -n 's/^$(v)=//p' .env | head -n 1))))
export $(DOTENV_VARS)
endif

# Chaves e token de desenvolvimento ficam fora do git, em .dev/.
DEV_DIR := $(CURDIR)/.dev
MCP_JWT_PUBLIC_KEY ?= $(DEV_DIR)/jwt.pub
export MCP_JWT_PUBLIC_KEY
MCP_DB ?= $(DEV_DIR)/assistente.db
export MCP_DB
# Os atendimentos do agente: o checkpoint de cada caso, separado do banco do servidor.
AGENT_STATE_DB ?= $(DEV_DIR)/atendimentos.sqlite
export AGENT_STATE_DB
SUB ?= G001
CASE ?= case_01
PAY ?= pay_01

.PHONY: help mcp-run mcp-test mcp-lint agent-run agent-test agent-lint agent-e2e dev-keys dev-token db-reset db-release obs-up obs-down

help: ## Lista os alvos
	@grep -E '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-11s %s\n", $$1, $$2}'

mcp-run: ## Sobe o servidor MCP (porta 8080, ou MCP_ADDR; precisa de make dev-keys e make db-reset)
	cd mcp-server && go run -ldflags "-X main.version=$(VERSION)" ./cmd/mcp-server

mcp-test: ## Roda os testes do servidor MCP, com o detector de corrida
	cd mcp-server && go test -race ./...

mcp-lint: ## Confere a formatação e roda o go vet e o golangci-lint, como a CI
	cd mcp-server && test -z "$$(gofmt -l .)" && go vet ./... && golangci-lint run ./...

agent-run: ## Abre o atendimento CASE=case_01 no agente (precisa de make mcp-run e MCP_TOKEN)
	cd agent && uv run assistente $(CASE)

agent-test: ## Roda os testes do agente (os e2e ficam de fora; veja agent-e2e)
	cd agent && uv run pytest

agent-lint: ## Confere a formatação, o lint e os tipos do agente, como a CI
	cd agent && uv run ruff format --check . && uv run ruff check . && uv run mypy src tests

agent-e2e: ## Sobe um servidor MCP descartável e roda contra ele os testes e2e do agente
	scripts/e2e.sh

dev-keys: ## Gera o par de chaves Ed25519 em .dev/ (não sobrescreve)
	cd mcp-server && go run ./cmd/devtoken keygen -out $(DEV_DIR)

dev-token: ## Emite o token de um gerente (SUB=G001), só para desenvolvimento
	@cd mcp-server && go run ./cmd/devtoken token -key $(DEV_DIR)/jwt.key -sub $(SUB)

db-reset: ## Apaga e recria o banco de desenvolvimento com o caso da demo (MCP_DB) e zera os atendimentos do agente
	@mkdir -p $(DEV_DIR)
	@# Um checkpoint velho retomaria um caso que o banco novo não tem mais assim.
	rm -f $(AGENT_STATE_DB)
	cd mcp-server && go run ./cmd/devdb reset

db-release: ## Simula o antifraude liberando a transação PAY=pay_01 (MCP_DB)
	cd mcp-server && go run ./cmd/devdb release $(PAY)

obs-up: ## Sobe o Grafana com Prometheus e Tempo (http://localhost:3000) e o coletor OTLP na porta 4318
	docker compose -f observability/compose.yaml up -d

obs-down: ## Derruba o container de observabilidade
	docker compose -f observability/compose.yaml down
