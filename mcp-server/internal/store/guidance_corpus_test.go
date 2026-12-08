package store

import (
	"strings"
	"testing"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/clock"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
)

// O corpus é carregado inteiro, com as três audiências, e os ids são únicos.
func TestSeedLoadsGuidance(t *testing.T) {
	db := openMemory(t)
	if err := Seed(t.Context(), db, clock.Fixed{T: seedNow}); err != nil {
		t.Fatalf("Seed: %v", err)
	}
	rows, err := db.QueryContext(t.Context(),
		`SELECT audience, COUNT(*) FROM guidance_passages GROUP BY audience`)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = rows.Close() }()
	counts := map[domain.Audience]int{}
	total := 0
	for rows.Next() {
		var a domain.Audience
		var n int
		if err := rows.Scan(&a, &n); err != nil {
			t.Fatal(err)
		}
		counts[a] = n
		total += n
	}
	if err := rows.Err(); err != nil {
		t.Fatal(err)
	}

	entries, err := loadGuidance()
	if err != nil {
		t.Fatal(err)
	}
	if total != len(entries) {
		t.Errorf("%d trechos no banco, %d no corpus", total, len(entries))
	}
	for _, a := range []domain.Audience{domain.AudienceCustomer, domain.AudienceManager, domain.AudienceRestricted} {
		if counts[a] == 0 {
			t.Errorf("nenhum trecho com audiência %s", a)
		}
	}
}

// Os trechos customer vão para a fala à cliente, e o verificador do agente
// barra a fala que insinua o motivo da retenção. Um trecho customer com um
// desses radicais seria barrado sempre que citado. A lista acompanha
// LEAK_TERMS em agent/src/assistant/verify.py.
func TestCustomerGuidanceAvoidsLeakTerms(t *testing.T) {
	leakTerms := []string{
		"alerta", "suspeit", "fraud", "contestac", "denuncia", "investigac", "lavagem", "coaf",
		"comunicacao de operac", "conta de destino", "conta destino", "conta do recebedor",
		"conta do favorecido", "titular da conta que recebeu",
	}
	entries, err := loadGuidance()
	if err != nil {
		t.Fatal(err)
	}
	for _, e := range entries {
		if e.Audience != domain.AudienceCustomer {
			continue
		}
		text := foldText(e.Title + " " + e.Text)
		for _, term := range leakTerms {
			if strings.Contains(text, term) {
				t.Errorf("trecho %s contém %q", e.ID, term)
			}
		}
	}
}
