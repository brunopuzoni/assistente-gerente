# Atalhos de desenvolvimento. Rode `make` para ver os alvos.

VERSION := $(shell git describe --tags --always --dirty 2>/dev/null || echo dev)

.PHONY: help mcp-run mcp-test mcp-lint

help: ## Lista os alvos
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

mcp-run: ## Sobe o servidor MCP (porta 8080, ou MCP_ADDR)
	cd mcp-server && go run -ldflags "-X main.version=$(VERSION)" ./cmd/mcp-server

mcp-test: ## Roda os testes do servidor MCP, com o detector de corrida
	cd mcp-server && go test -race ./...

mcp-lint: ## Confere a formatação e roda o go vet
	cd mcp-server && test -z "$$(gofmt -l .)" && go vet ./...
