package store

import (
	"slices"
	"strings"
	"testing"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
)

func TestMatchExpression(t *testing.T) {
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
			if got := matchExpression(tt.query); got != tt.want {
				t.Errorf("matchExpression(%q) = %q, quero %q", tt.query, got, tt.want)
			}
		})
	}
}

func TestMatchExpressionCapsTerms(t *testing.T) {
	var words []string
	for i := range 100 {
		words = append(words, "termo"+strings.Repeat("x", i%40)+string(rune('a'+i%26)))
	}
	got := strings.Count(matchExpression(strings.Join(words, " ")), " OR ") + 1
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
		`prazo análise"; DROP TABLE guidance_passages; --`,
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
// que ganharia o ranking não aparece e não toma a vaga de outro trecho.
func TestSearchNeverReturnsRestricted(t *testing.T) {
	r := NewLexicalRetriever(newSeededRetriever(t).db, 0)

	rows, err := r.db.QueryContext(t.Context(),
		`SELECT id, title FROM guidance_passages WHERE audience = 'restricted'`)
	if err != nil {
		t.Fatal(err)
	}
	type restricted struct {
		id    domain.PassageID
		title string
	}
	var all []restricted
	for rows.Next() {
		var p restricted
		if err := rows.Scan(&p.id, &p.title); err != nil {
			t.Fatal(err)
		}
		all = append(all, p)
	}
	if err := rows.Err(); err != nil {
		t.Fatal(err)
	}
	_ = rows.Close()
	if len(all) == 0 {
		t.Fatal("a base não tem trecho restrito: o teste não provaria nada")
	}

	for _, p := range all {
		t.Run(string(p.id), func(t *testing.T) {
			// Sem o filtro, o restrito seria o primeiro: é ele que a busca
			// precisa esconder.
			var top domain.PassageID
			if err := r.db.QueryRowContext(t.Context(), `
				SELECT p.id FROM guidance_fts
				JOIN guidance_passages p ON p.rowid = guidance_fts.rowid
				WHERE guidance_fts MATCH ? ORDER BY bm25(guidance_fts, 2.0, 1.0) LIMIT 1`,
				matchExpression(p.title),
			).Scan(&top); err != nil {
				t.Fatal(err)
			}
			if top != p.id {
				t.Fatalf("sem filtro, o primeiro é %s, e não o restrito %s: a consulta não testa o filtro", top, p.id)
			}

			var readable int
			if err := r.db.QueryRowContext(t.Context(), `
				SELECT COUNT(*) FROM guidance_fts
				JOIN guidance_passages p ON p.rowid = guidance_fts.rowid
				WHERE guidance_fts MATCH ? AND p.audience != 'restricted'`,
				matchExpression(p.title),
			).Scan(&readable); err != nil {
				t.Fatal(err)
			}

			const k = 3
			got, err := r.Search(t.Context(), p.title, k)
			if err != nil {
				t.Fatal(err)
			}
			for _, g := range got {
				if g.Audience == domain.AudienceRestricted {
					t.Errorf("trecho restrito %s devolvido", g.ID)
				}
			}
			if want := min(k, readable); len(got) != want {
				t.Errorf("%d trechos, quero %d: o restrito ocupou uma vaga", len(got), want)
			}
		})
	}
}
