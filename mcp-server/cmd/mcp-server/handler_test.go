package main

import (
	"crypto/ed25519"
	"crypto/rand"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/auth"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/tools"
)

// testServer sobe o handler com um verificador de verdade e devolve a chave
// privada para os testes emitirem tokens.
func testServer(t *testing.T) (*httptest.Server, ed25519.PrivateKey) {
	t.Helper()
	pub, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	v, err := auth.NewVerifier(auth.Config{
		PublicKey: pub,
		Issuer:    auth.DefaultIssuer,
		Audience:  auth.DefaultAudience,
	})
	if err != nil {
		t.Fatal(err)
	}
	logger := slog.New(slog.DiscardHandler)
	// O handshake e a listagem de tools não leem dados, então o store fica vazio.
	server, err := tools.NewServer(logger, nil, nil, "test", tools.Observability{})
	if err != nil {
		t.Fatal(err)
	}
	ts := httptest.NewServer(newHandler(logger, v.Verify, server))
	t.Cleanup(ts.Close)
	return ts, priv
}

func signToken(t *testing.T, key ed25519.PrivateKey) string {
	t.Helper()
	// O middleware do SDK compara a expiração com o relógio real.
	now := time.Now()
	s, err := jwt.NewWithClaims(jwt.SigningMethodEdDSA, auth.Claims{
		Role:      auth.RoleGerente,
		Issuer:    auth.DefaultIssuer,
		Subject:   "G001",
		Audience:  jwt.ClaimStrings{auth.DefaultAudience},
		IssuedAt:  jwt.NewNumericDate(now),
		ExpiresAt: jwt.NewNumericDate(now.Add(5 * time.Minute)),
	}).SignedString(key)
	if err != nil {
		t.Fatal(err)
	}
	return s
}

// bearer injeta o token em toda requisição, como o agente fará.
type bearer struct {
	token string
	next  http.RoundTripper
}

func (b bearer) RoundTrip(r *http.Request) (*http.Response, error) {
	r = r.Clone(r.Context())
	r.Header.Set("Authorization", "Bearer "+b.token)
	return b.next.RoundTrip(r)
}

func TestHealthzIsPublic(t *testing.T) {
	ts, _ := testServer(t)

	req, err := http.NewRequestWithContext(t.Context(), http.MethodGet, ts.URL+"/healthz", nil)
	if err != nil {
		t.Fatal(err)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, quero %d", resp.StatusCode, http.StatusOK)
	}
}

func TestMCPRejectsWithoutValidToken(t *testing.T) {
	ts, _ := testServer(t)
	_, otherKey, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}

	tests := []struct {
		name   string
		header string
	}{
		{"sem cabeçalho", ""},
		{"esquema Basic", "Basic dXNlcjpzZW5oYQ=="},
		{"token inválido", "Bearer nao-e-um-jwt"},
		{"assinado por outra chave", "Bearer " + signToken(t, otherKey)},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			body := `{"jsonrpc":"2.0","id":1,"method":"tools/list"}`
			req, err := http.NewRequestWithContext(t.Context(), http.MethodPost, ts.URL+"/mcp", strings.NewReader(body))
			if err != nil {
				t.Fatal(err)
			}
			req.Header.Set("Content-Type", "application/json")
			if tt.header != "" {
				req.Header.Set("Authorization", tt.header)
			}

			resp, err := http.DefaultClient.Do(req)
			if err != nil {
				t.Fatal(err)
			}
			_ = resp.Body.Close()

			if resp.StatusCode != http.StatusUnauthorized {
				t.Errorf("status = %d, quero %d", resp.StatusCode, http.StatusUnauthorized)
			}
		})
	}
}

func TestMCPHandshakeWithToken(t *testing.T) {
	ts, key := testServer(t)

	transport := &mcp.StreamableClientTransport{
		Endpoint:   ts.URL + "/mcp",
		HTTPClient: &http.Client{Transport: bearer{token: signToken(t, key), next: http.DefaultTransport}},
	}
	client := mcp.NewClient(&mcp.Implementation{Name: "teste", Version: "0"}, nil)
	session, err := client.Connect(t.Context(), transport, nil)
	if err != nil {
		t.Fatalf("conectar: %v", err)
	}
	defer func() { _ = session.Close() }()

	if got := session.InitializeResult().ServerInfo.Name; got != tools.ServerName {
		t.Errorf("nome do servidor = %q, quero %q", got, tools.ServerName)
	}
	if _, err := session.ListTools(t.Context(), nil); err != nil {
		t.Errorf("listar tools: %v", err)
	}
}
