# Atalhos de desenvolvimento. Rode `make` para ver os alvos.

VERSION := $(shell git describe --tags --always --dirty 2>/dev/null || echo dev)

# Chaves e token de desenvolvimento ficam fora do git, em .dev/.
DEV_DIR := $(CURDIR)/.dev
MCP_JWT_PUBLIC_KEY ?= $(DEV_DIR)/jwt.pub
export MCP_JWT_PUBLIC_KEY
MCP_DB ?= $(DEV_DIR)/assistente.db
export MCP_DB
SUB ?= G001

.PHONY: help mcp-run mcp-test mcp-lint dev-keys dev-token db-reset

help: ## Lista os alvos
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

mcp-run: ## Sobe o servidor MCP (porta 8080, ou MCP_ADDR; precisa de make dev-keys e make db-reset)
	cd mcp-server && go run -ldflags "-X main.version=$(VERSION)" ./cmd/mcp-server

mcp-test: ## Roda os testes do servidor MCP, com o detector de corrida
	cd mcp-server && go test -race ./...

mcp-lint: ## Confere a formatação e roda o go vet e o golangci-lint, como a CI
	cd mcp-server && test -z "$$(gofmt -l .)" && go vet ./... && golangci-lint run ./...

dev-keys: ## Gera o par de chaves Ed25519 em .dev/ (não sobrescreve)
	cd mcp-server && go run ./cmd/devtoken keygen -out $(DEV_DIR)

dev-token: ## Emite o token de um gerente (SUB=G001), só para desenvolvimento
	@cd mcp-server && go run ./cmd/devtoken token -key $(DEV_DIR)/jwt.key -sub $(SUB)

db-reset: ## Apaga e recria o banco de desenvolvimento com o caso da demo (MCP_DB)
	@mkdir -p $(DEV_DIR)
	cd mcp-server && go run ./cmd/devdb reset
