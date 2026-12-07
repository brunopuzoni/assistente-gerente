package store

import (
	"fmt"
	"path/filepath"
	"sync"
	"testing"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/clock"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
)

// Com um arquivo e várias conexões, como em produção, as tentativas
// concorrentes dependem do BEGIN IMMEDIATE e do busy_timeout: nenhuma falha
// com "database is locked", e a transação muda uma vez só.
func TestConcurrentCancelsOnFile(t *testing.T) {
	db, err := Open(t.Context(), filepath.Join(t.TempDir(), "test.db"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = db.Close() })
	clk := clock.Fixed{T: seedNow}
	if err := Seed(t.Context(), db, clk); err != nil {
		t.Fatal(err)
	}
	s := New(db, clk)

	const n = 8
	type result struct {
		r        CancelResult
		replayed bool
		err      error
	}
	results := make([]result, n)
	var wg sync.WaitGroup
	for i := range n {
		// Metade repete a mesma chave, a outra metade usa chaves próprias.
		key := domain.IdempotencyKey(fmt.Sprintf("00000000-0000-4000-8000-%012d", max(0, i-n/2)))
		wg.Go(func() {
			r, replayed, err := s.CancelHeldPayment(t.Context(), SeedManagerID, CancelRequest{CaseID: SeedCaseID, PaymentID: SeedPaymentID}, key)
			results[i] = result{r, replayed, err}
		})
	}
	wg.Wait()

	var done int
	for i, res := range results {
		if res.err != nil {
			t.Fatalf("tentativa %d: %v", i, res.err)
		}
		if res.r.Outcome == domain.CancelDone && !res.replayed {
			done++
		}
	}
	if done != 1 {
		t.Errorf("%d cancelamentos aplicados, quero 1: %+v", done, results)
	}

	var audited int
	if err := db.QueryRowContext(t.Context(), `SELECT COUNT(*) FROM audit_log`).Scan(&audited); err != nil {
		t.Fatal(err)
	}
	if audited != n {
		t.Errorf("%d linhas de auditoria, quero %d", audited, n)
	}
}
