package store

import (
	"slices"
	"strings"
	"testing"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
)

func TestMatchTerms(t *testing.T) {
	tests := []struct {
		name, query, want string
	}{
		{"acentos e maiúsculas", "Devolução", `"devolu"*`},
		{"palavras vazias", "o que é o MED?", `"med"*`},
		{"plural e vogal final", "prazos retidos", `"praz"* OR "retid"*`},
		{"termo repetido", "prazo prazos PRAZO", `"praz"*`},
		{"aspas e operadores", `"prazo" AND NOT (análise) OR NEAR(x y)`, `"praz"* OR "and"* OR "not"* OR "analis"* OR "or"* OR "near"*`},
		{"coluna e prefixo do FTS5", "title:prazo* ^golpe", `"titl"* OR "praz"* OR "golp"*`},
		{"só pontuação", `"*()^:-+`, ""},
		{"só palavras vazias", "o que é isso?", ""},
		{"letra solta", "a b c", ""},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if got := matchTerms(queryTerms(tt.query)); got != tt.want {
				t.Errorf("matchTerms(queryTerms(%q)) = %q, quero %q", tt.query, got, tt.want)
			}
		})
	}
}

func TestQueryTermsCapsTerms(t *testing.T) {
	var words []string
	for i := range 100 {
		words = append(words, "termo"+strings.Repeat("x", i%40)+string(rune('a'+i%26)))
	}
	got := len(queryTerms(strings.Join(words, " ")))
	if got > maxQueryTerms {
		t.Errorf("%d termos, quero no máximo %d", got, maxQueryTerms)
	}
}

// A pergunta é texto: nenhuma sintaxe do FTS5 nela quebra a busca, e os
// termos de verdade continuam achando o trecho.
func TestSearchTreatsQueryAsText(t *testing.T) {
	r := newSeededRetriever(t)

	queries := []string{
		`"prazo da análise`,
		`prazo" OR "*`,
		`NEAR(prazo análise, 2)`,
		`prazo AND NOT ( ) análise`,
		`title:prazo análise`,
		`{title text}: prazo análise`,
		`^prazo análise*`,
		`prazo análise"; DROP TABLE t; --`,
		`prazo + análise - - -`,
	}
	for _, q := range queries {
		t.Run(q, func(t *testing.T) {
			got, err := r.Search(t.Context(), q, 5)
			if err != nil {
				t.Fatalf("erro: %v", err)
			}
			if !slices.Contains(passageIDs(got), "gdn_prz01") {
				t.Errorf("recuperou %v, quero gdn_prz01 entre eles", passageIDs(got))
			}
		})
	}
}

func TestSearchAbstainsWithoutTerms(t *testing.T) {
	r := newSeededRetriever(t)
	for _, q := range []string{"", "   ", "o que é isso?", `"*"`} {
		t.Run(q, func(t *testing.T) {
			got, err := r.Search(t.Context(), q, 5)
			if err != nil {
				t.Fatal(err)
			}
			if got == nil || len(got) != 0 {
				t.Errorf("recuperou %v, quero lista vazia", got)
			}
		})
	}
}

func TestSearchLimitsK(t *testing.T) {
	r := NewLexicalRetriever(newSeededRetriever(t).db, 0)
	const q = "PIX análise cliente golpe prazo cancelar devolução"

	tests := []struct {
		k, want int
	}{
		{0, 1},
		{3, 3},
		{100, MaxGuidanceResults},
	}
	for _, tt := range tests {
		got, err := r.Search(t.Context(), q, tt.k)
		if err != nil {
			t.Fatal(err)
		}
		if len(got) != tt.want {
			t.Errorf("k = %d: %d trechos, quero %d", tt.k, len(got), tt.want)
		}
	}
}

func TestSearchOrdersByScore(t *testing.T) {
	r := newSeededRetriever(t)
	got, err := r.Search(t.Context(), "devolução pelo MED", MaxGuidanceResults)
	if err != nil {
		t.Fatal(err)
	}
	if len(got) < 2 {
		t.Fatalf("recuperou %d trechos, quero pelo menos 2", len(got))
	}
	for i := 1; i < len(got); i++ {
		if got[i].Score > got[i-1].Score {
			t.Errorf("trecho %d (%.2f) acima do anterior (%.2f)", i, got[i].Score, got[i-1].Score)
		}
	}
	for _, p := range got {
		if p.Score < DefaultGuidanceMinScore {
			t.Errorf("trecho %s com score %.2f, abaixo do mínimo", p.ID, p.Score)
		}
	}
}

// O filtro de audiência fica na consulta, antes do LIMIT: o trecho restrito
// que ganharia o ranking não aparece e não toma a vaga de outro trecho. Num
// corpus controlado, porque no real os títulos restritos quase não têm termos
// em comum com os trechos legíveis, e o filtro de cobertura os descartaria
// antes de disputarem a vaga.
func TestSearchNeverReturnsRestricted(t *testing.T) {
	db := openMemory(t)
	ctx := t.Context()
	passages := []struct{ id, audience, title, text string }{
		{"gdn_r1", "restricted", "Prazo da análise", "Prazo interno da análise, prazo e análise."},
		{"gdn_c1", "customer", "Prazo da análise", "Texto um."},
		{"gdn_c2", "customer", "Prazo da análise", "Texto dois."},
		{"gdn_m1", "manager", "Prazo da análise", "Texto três."},
		{"gdn_m2", "manager", "Prazo da análise", "Texto quatro."},
	}
	for _, p := range passages {
		if _, err := db.ExecContext(ctx,
			`INSERT INTO guidance_passages (id, audience, title, text) VALUES (?, ?, ?, ?)`,
			p.id, p.audience, p.title, p.text,
		); err != nil {
			t.Fatal(err)
		}
	}
	const query = "prazo da análise"

	// Sem o filtro, o restrito seria o primeiro: é ele que a busca precisa
	// esconder.
	var top domain.PassageID
	if err := db.QueryRowContext(ctx, `
		SELECT p.id FROM guidance_fts
		JOIN guidance_passages p ON p.rowid = guidance_fts.rowid
		WHERE guidance_fts MATCH ? ORDER BY bm25(guidance_fts, 2.0, 1.0) LIMIT 1`,
		matchTerms(queryTerms(query)),
	).Scan(&top); err != nil {
		t.Fatal(err)
	}
	if top != "gdn_r1" {
		t.Fatalf("sem filtro, o primeiro é %s, e não o restrito: a consulta não testa o filtro", top)
	}

	const k = 3
	got, err := NewLexicalRetriever(db, 0).Search(ctx, query, k)
	if err != nil {
		t.Fatal(err)
	}
	for _, g := range got {
		if g.Audience == domain.AudienceRestricted {
			t.Errorf("trecho restrito %s devolvido", g.ID)
		}
	}
	if len(got) != k {
		t.Errorf("%d trechos, quero %d: o restrito ocupou uma vaga", len(got), k)
	}
}

// Um trecho só fica com pelo menos metade dos termos da pergunta, contados
// por prefixo, como na busca.
func TestCoversHalf(t *testing.T) {
	p := Passage{Title: "Cancelar um PIX em análise", Text: "O valor volta para a conta."}
	tests := []struct {
		query string
		want  bool
	}{
		{"cancelamento do PIX", true},
		{"cancelar PIX cartão", true},
		{"cancelar cartão crédito", false},
		{"segunda via do cartão de crédito", false},
		{"análise", true},
		{"cheque", false},
	}
	for _, tt := range tests {
		t.Run(tt.query, func(t *testing.T) {
			if got := coversHalf(queryTerms(tt.query), p); got != tt.want {
				t.Errorf("coversHalf(%v) = %v, quero %v", queryTerms(tt.query), got, tt.want)
			}
		})
	}
}
