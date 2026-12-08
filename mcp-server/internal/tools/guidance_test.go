package tools

import (
	"context"
	"errors"
	"log/slog"
	"slices"
	"testing"

	mcpauth "github.com/modelcontextprotocol/go-sdk/auth"
	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/store"
)

func TestSearchGuidanceSplitsAudiences(t *testing.T) {
	e := newEnv(t)
	out := decode[guidanceOutput](t, e.call(t, store.SeedManagerID, "search_guidance",
		map[string]any{"query": "Ela ainda pode pedir a devolução pelo MED?", "limit": 8}))

	if !out.Found {
		t.Fatal("found = false, quero true")
	}
	sections := []struct {
		name     string
		passages []guidancePassage
		want     domain.PassageID
	}{
		{"for_customer", out.ForCustomer.Passages, "gdn_med01"},
		{"for_manager", out.ForManager.Passages, "gdn_med03"},
	}
	var ranks []int
	for _, s := range sections {
		t.Run(s.name, func(t *testing.T) {
			if !slices.ContainsFunc(s.passages, func(p guidancePassage) bool { return p.ID == s.want }) {
				t.Errorf("sem %s na seção", s.want)
			}
			for i := 1; i < len(s.passages); i++ {
				if s.passages[i].Rank <= s.passages[i-1].Rank {
					t.Errorf("seção fora da ordem do rank: %d depois de %d", s.passages[i].Rank, s.passages[i-1].Rank)
				}
			}
		})
		for _, p := range s.passages {
			ranks = append(ranks, int(p.Rank))
		}
	}

	// O rank é a posição no ranking único: as duas seções juntas formam
	// 1..n, sem buraco nem repetição.
	slices.Sort(ranks)
	for i, r := range ranks {
		if r != i+1 {
			t.Fatalf("ranks %v, quero 1..%d", ranks, len(ranks))
		}
	}
	if len(ranks) > 8 {
		t.Errorf("%d trechos, quero no máximo o limit 8", len(ranks))
	}
}

func TestSearchGuidanceLimit(t *testing.T) {
	e := newEnv(t)
	const q = "PIX em análise, prazo, cancelamento e devolução pelo MED"

	tests := []struct {
		name string
		args map[string]any
		want int
	}{
		{"padrão", map[string]any{"query": q}, int(defaultGuidanceLimit)},
		{"limit 2", map[string]any{"query": q, "limit": 2}, 2},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			out := decode[guidanceOutput](t, e.call(t, store.SeedManagerID, "search_guidance", tt.args))
			if got := len(out.ForCustomer.Passages) + len(out.ForManager.Passages); got != tt.want {
				t.Errorf("%d trechos, quero %d", got, tt.want)
			}
		})
	}
}

// Sem resposta na base, o resultado é found false com as listas vazias, e
// não um erro.
func TestSearchGuidanceAbstains(t *testing.T) {
	e := newEnv(t)
	res := e.call(t, store.SeedManagerID, "search_guidance", map[string]any{"query": "Qual a cotação do dólar hoje?"})
	out := decode[guidanceOutput](t, res)

	if out.Found {
		t.Error("found = true, quero false")
	}
	if out.ForCustomer.Passages == nil || out.ForManager.Passages == nil {
		t.Error("lista nula: quero lista vazia")
	}
	if len(out.ForCustomer.Passages)+len(out.ForManager.Passages) != 0 {
		t.Errorf("trechos devolvidos: %+v", out)
	}
}

// Aspas, operadores e parênteses do FTS5 na query não viram sintaxe.
func TestSearchGuidanceQueryIsText(t *testing.T) {
	e := newEnv(t)
	for _, q := range []string{
		`prazo" OR "*`,
		`NEAR(prazo análise) AND NOT (`,
		`title:prazo análise; DROP TABLE guidance_passages; --`,
	} {
		t.Run(q, func(t *testing.T) {
			out := decode[guidanceOutput](t, e.call(t, store.SeedManagerID, "search_guidance", map[string]any{"query": q}))
			if !slices.ContainsFunc(out.ForCustomer.Passages, func(p guidancePassage) bool { return p.ID == "gdn_prz01" }) {
				t.Errorf("sem gdn_prz01 no resultado: %+v", out)
			}
		})
	}
}

// fakeRetriever devolve trechos fixos, para provar a última barreira da tool.
type fakeRetriever struct {
	passages []store.Passage
	err      error
}

func (f fakeRetriever) Search(context.Context, string, int) ([]store.Passage, error) {
	return f.passages, f.err
}

// Mesmo que um retriever com defeito devolva um trecho restrito, a tool não
// tem seção para ele, e o rank continua contínuo.
func TestToGuidanceOutputDropsOtherAudiences(t *testing.T) {
	h := handlers{logger: slog.New(slog.DiscardHandler)}
	out := toGuidanceOutput(t.Context(), h, []store.Passage{
		{ID: "gdn_a", Audience: domain.AudienceRestricted, Title: "restrito", Text: "restrito"},
		{ID: "gdn_b", Audience: domain.AudienceManager, Title: "b", Text: "b"},
		{ID: "gdn_c", Audience: "", Title: "sem audiência", Text: "sem audiência"},
		{ID: "gdn_d", Audience: domain.AudienceCustomer, Title: "d", Text: "d"},
	})

	want := guidanceOutput{
		Found:       true,
		ForCustomer: guidanceSection{Passages: []guidancePassage{{ID: "gdn_d", Title: "d", Text: "d", Rank: 2}}},
		ForManager:  guidanceSection{Passages: []guidancePassage{{ID: "gdn_b", Title: "b", Text: "b", Rank: 1}}},
	}
	if !slices.Equal(out.ForCustomer.Passages, want.ForCustomer.Passages) ||
		!slices.Equal(out.ForManager.Passages, want.ForManager.Passages) || out.Found != want.Found {
		t.Errorf("= %+v, quero %+v", out, want)
	}
}

func TestSearchGuidanceHidesRetrieverErrors(t *testing.T) {
	h := handlers{retriever: fakeRetriever{err: errors.New("no such table: guidance_fts")}, logger: slog.New(slog.DiscardHandler)}
	_, _, err := h.searchGuidance(t.Context(), callAs(store.SeedManagerID), guidanceInput{Query: "prazo"})
	if !errors.Is(err, errInternal) {
		t.Errorf("erro = %v, quero o erro genérico", err)
	}
}

// callAs é a requisição como o middleware de autenticação a entrega ao
// handler, com o gerente do token.
func callAs(sub string) *mcp.CallToolRequest {
	return &mcp.CallToolRequest{Extra: &mcp.RequestExtra{TokenInfo: &mcpauth.TokenInfo{UserID: sub}}}
}
