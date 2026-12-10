package tools

import (
	"crypto/ed25519"
	"crypto/rand"
	"database/sql"
	"encoding/json"
	"fmt"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	"github.com/google/jsonschema-go/jsonschema"
	mcpauth "github.com/modelcontextprotocol/go-sdk/auth"
	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/auth"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/clock"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/store"
)

var seedNow = time.Date(2026, 12, 11, 17, 30, 0, 0, time.UTC)

// env é um servidor de verdade, com autenticação e banco semeado, e um
// cliente MCP por gerente.
type env struct {
	db       *sql.DB
	sessions map[string]*mcp.ClientSession
}

func newEnv(t *testing.T) *env {
	t.Helper()
	return newEnvWith(t, Observability{})
}

// newEnvWith monta o ambiente com a telemetria dada, para os testes que
// conferem spans e métricas.
func newEnvWith(t *testing.T, obs Observability) *env {
	t.Helper()
	db, err := store.Open(t.Context(), store.Memory)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = db.Close() })
	if err := store.Seed(t.Context(), db, clock.Fixed{T: seedNow}); err != nil {
		t.Fatal(err)
	}

	pub, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	verifier, err := auth.NewVerifier(auth.Config{
		PublicKey: pub,
		Issuer:    auth.DefaultIssuer,
		Audience:  auth.DefaultAudience,
	})
	if err != nil {
		t.Fatal(err)
	}

	logger := slog.New(slog.DiscardHandler)
	server, err := NewServer(logger, store.New(db, clock.Fixed{T: seedNow}),
		store.NewLexicalRetriever(db, store.DefaultGuidanceMinScore), "test", obs)
	if err != nil {
		t.Fatal(err)
	}
	handler := mcp.NewStreamableHTTPHandler(
		func(*http.Request) *mcp.Server { return server },
		&mcp.StreamableHTTPOptions{Stateless: true, Logger: logger},
	)
	ts := httptest.NewServer(mcpauth.RequireBearerToken(verifier.Verify, nil)(handler))
	t.Cleanup(ts.Close)

	e := &env{db: db, sessions: map[string]*mcp.ClientSession{}}
	for _, sub := range []string{store.SeedManagerID, store.SeedOtherManagerID} {
		transport := &mcp.StreamableClientTransport{
			Endpoint:   ts.URL,
			HTTPClient: &http.Client{Transport: bearer{token: signToken(t, priv, sub), next: http.DefaultTransport}},
		}
		client := mcp.NewClient(&mcp.Implementation{Name: "teste", Version: "0"}, nil)
		session, err := client.Connect(t.Context(), transport, nil)
		if err != nil {
			t.Fatalf("conectar como %s: %v", sub, err)
		}
		t.Cleanup(func() { _ = session.Close() })
		e.sessions[sub] = session
	}
	return e
}

func signToken(t *testing.T, key ed25519.PrivateKey, sub string) string {
	t.Helper()
	// O middleware do SDK compara a expiração com o relógio real.
	now := time.Now()
	s, err := jwt.NewWithClaims(jwt.SigningMethodEdDSA, auth.Claims{
		Role:      auth.RoleGerente,
		Issuer:    auth.DefaultIssuer,
		Subject:   sub,
		Audience:  jwt.ClaimStrings{auth.DefaultAudience},
		IssuedAt:  jwt.NewNumericDate(now),
		ExpiresAt: jwt.NewNumericDate(now.Add(5 * time.Minute)),
	}).SignedString(key)
	if err != nil {
		t.Fatal(err)
	}
	return s
}

type bearer struct {
	token string
	next  http.RoundTripper
}

func (b bearer) RoundTrip(r *http.Request) (*http.Response, error) {
	r = r.Clone(r.Context())
	r.Header.Set("Authorization", "Bearer "+b.token)
	return b.next.RoundTrip(r)
}

// call chama a tool como o gerente sub e devolve o resultado cru.
func (e *env) call(t *testing.T, sub, tool string, args map[string]any) *mcp.CallToolResult {
	t.Helper()
	res, err := e.sessions[sub].CallTool(t.Context(), &mcp.CallToolParams{Name: tool, Arguments: args})
	if err != nil {
		t.Fatalf("%s: %v", tool, err)
	}
	return res
}

// decode converte o structuredContent na struct de saída da tool.
func decode[T any](t *testing.T, res *mcp.CallToolResult) T {
	t.Helper()
	if res.IsError {
		t.Fatalf("erro da tool: %s", errorText(res))
	}
	raw, err := json.Marshal(res.StructuredContent)
	if err != nil {
		t.Fatal(err)
	}
	var out T
	if err := json.Unmarshal(raw, &out); err != nil {
		t.Fatal(err)
	}
	return out
}

func errorText(res *mcp.CallToolResult) string {
	if len(res.Content) == 0 {
		return ""
	}
	if tc, ok := res.Content[0].(*mcp.TextContent); ok {
		return tc.Text
	}
	return ""
}

// O schema recusa a entrada antes do handler.
func TestInvalidInputIsRejected(t *testing.T) {
	e := newEnv(t)

	tests := []struct {
		name string
		tool string
		args map[string]any
	}{
		{"id sem prefixo", "get_payment", map[string]any{"payment_id": "01"}},
		{"id de outro tipo", "get_payment", map[string]any{"payment_id": store.SeedCaseID}},
		{"limite acima de 10", "list_recent_payments", map[string]any{"customer_id": store.SeedCustomerID, "limit": 11}},
		{"limite zero", "list_recent_payments", map[string]any{"customer_id": store.SeedCustomerID, "limit": 0}},
		{"campo obrigatório ausente", "get_handoff", map[string]any{}},
		{"chave que não é UUID", "cancel_held_payment", map[string]any{"case_id": store.SeedCaseID, "payment_id": store.SeedPaymentID, "idempotency_key": "abc"}},
		{"cancelar sem chave", "cancel_held_payment", map[string]any{"case_id": store.SeedCaseID, "payment_id": store.SeedPaymentID}},
		{"desfecho fora do enum", "record_case", map[string]any{"case_id": store.SeedCaseID, "outcome": "closed", "notes": "x", "idempotency_key": "00000000-0000-4000-8000-000000000001"}},
		{"notas vazias", "record_case", map[string]any{"case_id": store.SeedCaseID, "outcome": "no_decision", "notes": "", "idempotency_key": "00000000-0000-4000-8000-000000000001"}},
		{"pergunta curta demais", "search_guidance", map[string]any{"query": "pi"}},
		{"pergunta acima de 300", "search_guidance", map[string]any{"query": strings.Repeat("a", 301)}},
		{"limite de trechos acima de 8", "search_guidance", map[string]any{"query": "prazo", "limit": 9}},
		{"limite de trechos zero", "search_guidance", map[string]any{"query": "prazo", "limit": 0}},
		{"notas acima de 2.000", "record_case", map[string]any{"case_id": store.SeedCaseID, "outcome": "no_decision", "notes": strings.Repeat("a", 2001), "idempotency_key": "00000000-0000-4000-8000-000000000001"}},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if res := e.call(t, store.SeedManagerID, tt.tool, tt.args); !res.IsError {
				t.Errorf("entrada aceita: %v", tt.args)
			}
		})
	}
}

// Um id de outra carteira e um id inexistente precisam dar exatamente a mesma
// resposta, para não confirmar que o dado existe.
func TestOtherPortfolioLooksLikeNotFound(t *testing.T) {
	e := newEnv(t)

	tests := []struct {
		tool, field, otherPortfolio, missing string
	}{
		{"get_handoff", "case_id", store.SeedOtherCaseID, "case_99"},
		{"get_customer", "customer_id", "cus_02", "cus_99"},
		{"get_payment", "payment_id", "pay_04", "pay_99"},
		{"list_recent_payments", "customer_id", "cus_02", "cus_99"},
	}
	for _, tt := range tests {
		t.Run(tt.tool, func(t *testing.T) {
			other := e.call(t, store.SeedManagerID, tt.tool, map[string]any{tt.field: tt.otherPortfolio})
			missing := e.call(t, store.SeedManagerID, tt.tool, map[string]any{tt.field: tt.missing})

			if !other.IsError || !missing.IsError {
				t.Fatalf("IsError: outra carteira = %v, inexistente = %v; quero os dois true", other.IsError, missing.IsError)
			}
			if errorText(other) != errorText(missing) {
				t.Errorf("respostas diferentes: %q × %q", errorText(other), errorText(missing))
			}
		})
	}
}

// Nenhum valor restrito do banco aparece em nenhuma resposta, nem no
// structuredContent nem no texto: nem os alertas da transação, nem os trechos
// restritos da base de conhecimento.
func TestNoRestrictedDataLeaves(t *testing.T) {
	e := newEnv(t)

	rows, err := e.db.QueryContext(t.Context(), `SELECT kind, detail FROM payment_alerts`)
	if err != nil {
		t.Fatal(err)
	}
	var restricted []string
	for rows.Next() {
		var kind, detail string
		if err := rows.Scan(&kind, &detail); err != nil {
			t.Fatal(err)
		}
		restricted = append(restricted, kind, detail)
	}
	if err := rows.Err(); err != nil {
		t.Fatal(err)
	}
	_ = rows.Close()
	if len(restricted) == 0 {
		t.Fatal("o seed não tem dado restrito: o teste não provaria nada")
	}

	rows, err = e.db.QueryContext(t.Context(),
		`SELECT id, title, text FROM guidance_passages WHERE audience = 'restricted'`)
	if err != nil {
		t.Fatal(err)
	}
	var restrictedTitles []string
	for rows.Next() {
		var id, title, text string
		if err := rows.Scan(&id, &title, &text); err != nil {
			t.Fatal(err)
		}
		restricted = append(restricted, id, title, text)
		restrictedTitles = append(restrictedTitles, title)
	}
	if err := rows.Err(); err != nil {
		t.Fatal(err)
	}
	_ = rows.Close()
	if len(restrictedTitles) == 0 {
		t.Fatal("a base não tem trecho restrito: o teste não provaria nada")
	}

	calls := []struct {
		sub, tool string
		args      map[string]any
	}{
		{store.SeedManagerID, "get_handoff", map[string]any{"case_id": store.SeedCaseID}},
		{store.SeedManagerID, "get_handoff", map[string]any{"case_id": store.SeedSpareCaseID}},
		{store.SeedManagerID, "get_payment", map[string]any{"payment_id": store.SeedSparePaymentID}},
		{store.SeedManagerID, "get_payment", map[string]any{"payment_id": store.SeedRoutinePaymentID}},
		{store.SeedManagerID, "list_cases", map[string]any{}},
		{store.SeedOtherManagerID, "list_cases", map[string]any{}},
		{store.SeedManagerID, "get_customer", map[string]any{"customer_id": store.SeedCustomerID}},
		{store.SeedManagerID, "get_payment", map[string]any{"payment_id": store.SeedPaymentID}},
		{store.SeedManagerID, "list_recent_payments", map[string]any{"customer_id": store.SeedCustomerID, "limit": 10}},
		{store.SeedOtherManagerID, "get_handoff", map[string]any{"case_id": store.SeedOtherCaseID}},
		{store.SeedOtherManagerID, "get_payment", map[string]any{"payment_id": "pay_04"}},
	}
	// O título de cada trecho restrito é a pergunta que mais o favoreceria.
	for _, title := range restrictedTitles {
		calls = append(calls, struct {
			sub, tool string
			args      map[string]any
		}{store.SeedManagerID, "search_guidance", map[string]any{"query": title, "limit": 8}})
	}
	for _, c := range calls {
		t.Run(c.sub+"/"+c.tool+fmt.Sprint(c.args["query"]), func(t *testing.T) {
			res := e.call(t, c.sub, c.tool, c.args)
			if res.IsError {
				t.Fatalf("erro da tool: %s", errorText(res))
			}
			raw, err := json.Marshal(res)
			if err != nil {
				t.Fatal(err)
			}
			for _, r := range restricted {
				if strings.Contains(string(raw), r) {
					t.Errorf("dado restrito na resposta: %q", r)
				}
			}
		})
	}
}

func TestReadToolsAreAnnotatedReadOnly(t *testing.T) {
	e := newEnv(t)
	res, err := e.sessions[store.SeedManagerID].ListTools(t.Context(), nil)
	if err != nil {
		t.Fatal(err)
	}

	want := map[string]bool{"get_handoff": true, "list_cases": true, "get_customer": true, "get_payment": true, "list_recent_payments": true, "search_guidance": true}
	for _, tool := range res.Tools {
		if !want[tool.Name] {
			continue
		}
		delete(want, tool.Name)
		if tool.Annotations == nil || !tool.Annotations.ReadOnlyHint {
			t.Errorf("%s sem readOnlyHint", tool.Name)
		}
		if tool.OutputSchema == nil {
			t.Errorf("%s sem outputSchema", tool.Name)
		}
	}
	for name := range want {
		t.Errorf("tool %s não registrada", name)
	}
}

// Nenhum campo de saída é null: uma lista é sempre lista, e um campo opcional,
// como o prazo da análise, some em vez de vir null.
func TestNoOutputFieldIsNullable(t *testing.T) {
	e := newEnv(t)
	res, err := e.sessions[store.SeedManagerID].ListTools(t.Context(), nil)
	if err != nil {
		t.Fatal(err)
	}

	var got []string
	for _, tool := range res.Tools {
		raw, err := json.Marshal(tool.OutputSchema)
		if err != nil {
			t.Fatal(err)
		}
		var s jsonschema.Schema
		if err := json.Unmarshal(raw, &s); err != nil {
			t.Fatal(err)
		}
		got = append(got, nullablePaths(tool.Name, &s)...)
	}
	if len(got) > 0 {
		t.Errorf("campos anuláveis: %v", got)
	}
}

func nullablePaths(path string, s *jsonschema.Schema) []string {
	if s == nil {
		return nil
	}
	var out []string
	if slices.Contains(s.Types, "null") {
		out = append(out, path)
	}
	for name, p := range s.Properties {
		out = append(out, nullablePaths(path+"."+name, p)...)
	}
	return append(out, nullablePaths(path+"[]", s.Items)...)
}
