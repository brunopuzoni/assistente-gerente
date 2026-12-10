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
# A tela do gerente escuta só nesta máquina. No WSL2, o navegador do Windows
# perde o websocket pelo repasse do localhost: use o IP do WSL (veja o README).
UI_ADDRESS ?= 127.0.0.1

.PHONY: help mcp-run mcp-test mcp-lint agent-run ui agent-test agent-lint agent-e2e agent-eval dev-keys dev-token db-reset db-release obs-up obs-down \
	up down docker-agent docker-agent-build docker-token docker-db-reset docker-db-release docker-clean

help: ## Lista os alvos
	@grep -E '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-18s %s\n", $$1, $$2}'

mcp-run: ## Sobe o servidor MCP (porta 8080, ou MCP_ADDR; precisa de make dev-keys e make db-reset)
	cd mcp-server && go run -ldflags "-X main.version=$(VERSION)" ./cmd/mcp-server

mcp-test: ## Roda os testes do servidor MCP, com o detector de corrida
	cd mcp-server && go test -race ./...

mcp-lint: ## Confere a formatação e roda o go vet e o golangci-lint, como a CI
	cd mcp-server && test -z "$$(gofmt -l .)" && go vet ./... && golangci-lint run ./...

agent-run: ## Abre o atendimento CASE=case_01 no agente (precisa de make mcp-run e MCP_TOKEN)
	cd agent && uv run assistente $(CASE)

ui: ## Abre o atendimento CASE=case_01 na tela do gerente, em http://$(UI_ADDRESS):8501 (precisa de make mcp-run e MCP_TOKEN)
	@# Só local: o token fica no processo e nunca vai para o navegador.
	cd agent && UI_CASE=$(CASE) uv run streamlit run streamlit_app.py \
		--server.address $(UI_ADDRESS) --server.headless true --browser.gatherUsageStats false --client.toolbarMode minimal

agent-test: ## Roda os testes do agente (os e2e ficam de fora; veja agent-e2e)
	cd agent && uv run pytest

agent-lint: ## Confere a formatação, o lint e os tipos do agente, como a CI
	cd agent && uv run ruff format --check . && uv run ruff check . && uv run mypy src tests evaluation streamlit_app.py

agent-e2e: ## Sobe um servidor MCP descartável e roda contra ele os testes e2e do agente
	scripts/e2e.sh

agent-eval: ## Avalia o agente com o Claude de verdade (custa; ARGS="--repetitions 1" para uma rodada)
	scripts/eval.sh $(ARGS)

dev-keys: ## Gera o par de chaves Ed25519 em .dev/ (não sobrescreve)
	cd mcp-server && go run ./cmd/devtoken keygen -out $(DEV_DIR)

dev-token: ## Emite o token de um gerente (SUB=G001), só para desenvolvimento
	@cd mcp-server && go run ./cmd/devtoken token -key $(DEV_DIR)/jwt.key -sub $(SUB)

db-reset: ## Apaga e recria o banco de desenvolvimento com os casos da demo (MCP_DB) e zera os atendimentos do agente
	@mkdir -p $(DEV_DIR)
	@# Um checkpoint velho retomaria um caso que o banco novo não tem mais assim.
	rm -f $(AGENT_STATE_DB)
	cd mcp-server && go run ./cmd/devdb reset

db-release: ## Simula o antifraude liberando a transação PAY=pay_01 (MCP_DB)
	cd mcp-server && go run ./cmd/devdb release $(PAY)

obs-up: ## Sobe o Grafana com Prometheus e Tempo (http://localhost:3000) e o coletor OTLP na porta 4318
	@# O mesmo projeto do make up: um coletor só, sem disputa pelas portas.
	docker compose up -d lgtm

obs-down: ## Derruba o container de observabilidade
	docker compose rm --stop --force lgtm

# Tudo em containers (compose.yaml): chaves, banco e atendimentos ficam em
# volumes, e o token sai do devtools do Compose.
DOCKER_TOKEN = docker compose run --rm -T devtools devtoken token -key /keys/jwt.key -sub $(SUB)
AGENT_STATE_FILES = /state/atendimentos.sqlite /state/atendimentos.sqlite-wal /state/atendimentos.sqlite-shm

up: ## Sobe com Docker o servidor MCP (porta 8080, banco semeado na primeira vez) e o Grafana (porta 3000)
	VERSION=$(VERSION) docker compose up -d --build

down: ## Derruba o Compose, mantendo chaves, banco e atendimentos nos volumes
	docker compose --profile agent down

# Sem --build: reconstruir a cada abertura deixava lento sair e reabrir o
# caso. O Compose só constrói a imagem quando ela ainda não existe.
docker-agent: ## Abre o atendimento CASE=case_01 no agente do Compose, com um token novo de SUB=G001
	@token="$$($(DOCKER_TOKEN))" && MCP_TOKEN="$$token" docker compose run --rm agent $(CASE)

docker-agent-build: ## Reconstrói a imagem do agente, depois de mudar o código, e abre o atendimento
	docker compose --profile agent build agent
	@$(MAKE) --no-print-directory docker-agent

docker-token: ## Emite o token de um gerente (SUB=G001) com as chaves do Compose
	@$(DOCKER_TOKEN)

docker-db-reset: ## Recria o banco do Compose com os casos da demo e zera os atendimentos do agente
	docker compose run --rm --no-deps -T --entrypoint rm agent -f $(AGENT_STATE_FILES)
	docker compose run --rm -T devtools devdb reset
	@# O servidor continuaria lendo o arquivo apagado, que segue aberto.
	docker compose restart mcp-server

docker-db-release: ## Simula o antifraude liberando a transação PAY=pay_01 no banco do Compose
	docker compose run --rm -T devtools devdb release $(PAY)

docker-clean: ## Derruba o Compose e apaga os volumes: chaves, banco e atendimentos
	docker compose --profile agent down --volumes
