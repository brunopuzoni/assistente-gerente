package main

import (
	"encoding/json"
	"log/slog"
	"net/http"

	mcpauth "github.com/modelcontextprotocol/go-sdk/auth"
	"github.com/modelcontextprotocol/go-sdk/mcp"
)

const serverName = "assistente-gerente"

func newHandler(logger *slog.Logger, verify mcpauth.TokenVerifier) http.Handler {
	server := mcp.NewServer(
		&mcp.Implementation{Name: serverName, Version: version},
		&mcp.ServerOptions{Logger: logger},
	)

	// Sem sessão no servidor: cada requisição traz o próprio token, e qualquer
	// réplica pode atendê-la.
	mcpHandler := mcp.NewStreamableHTTPHandler(
		func(*http.Request) *mcp.Server { return server },
		&mcp.StreamableHTTPOptions{Stateless: true, Logger: logger},
	)

	mux := http.NewServeMux()
	mux.Handle("/mcp", mcpauth.RequireBearerToken(verify, nil)(mcpHandler))
	mux.HandleFunc("GET /healthz", healthz)
	return mux
}

// healthz fica fora da autenticação para o health check do Docker Compose.
func healthz(w http.ResponseWriter, _ *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]string{"status": "ok", "version": version})
}
