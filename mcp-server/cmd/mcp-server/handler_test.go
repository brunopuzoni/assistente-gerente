package main

import (
	"log/slog"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func TestHealthz(t *testing.T) {
	h := newHandler(slog.New(slog.DiscardHandler))

	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/healthz", nil))

	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d, quero %d", rec.Code, http.StatusOK)
	}
}

func TestMCPHandshake(t *testing.T) {
	ts := httptest.NewServer(newHandler(slog.New(slog.DiscardHandler)))
	defer ts.Close()

	client := mcp.NewClient(&mcp.Implementation{Name: "teste", Version: "0"}, nil)
	session, err := client.Connect(t.Context(), &mcp.StreamableClientTransport{Endpoint: ts.URL + "/mcp"}, nil)
	if err != nil {
		t.Fatalf("conectar: %v", err)
	}
	defer session.Close()

	if got := session.InitializeResult().ServerInfo.Name; got != serverName {
		t.Errorf("nome do servidor = %q, quero %q", got, serverName)
	}
	if _, err := session.ListTools(t.Context(), nil); err != nil {
		t.Errorf("listar tools: %v", err)
	}
}
