package store

import (
	"errors"
	"testing"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/clock"
)

func seededStore(t *testing.T) *Store {
	t.Helper()
	db := openMemory(t)
	if err := Seed(t.Context(), db, clock.Fixed{T: seedNow}); err != nil {
		t.Fatalf("Seed: %v", err)
	}
	return New(db, clock.Fixed{T: seedNow})
}

// Para quem não é da carteira, o que existe e o que não existe dão o mesmo
// erro.
func TestReadsOutsidePortfolioAreNotFound(t *testing.T) {
	s := seededStore(t)
	ctx := t.Context()

	tests := []struct {
		name string
		read func(managerID string) error
	}{
		{"caso", func(m string) error { _, err := s.Case(ctx, m, SeedCaseID); return err }},
		{"cliente", func(m string) error { _, err := s.Customer(ctx, m, SeedCustomerID); return err }},
		{"transação", func(m string) error { _, err := s.Payment(ctx, m, SeedPaymentID); return err }},
		{"transações recentes", func(m string) error { _, err := s.RecentPayments(ctx, m, SeedCustomerID, 5); return err }},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if err := tt.read(SeedManagerID); err != nil {
				t.Fatalf("gerente da carteira: %v", err)
			}
			if err := tt.read(SeedOtherManagerID); !errors.Is(err, ErrNotFound) {
				t.Errorf("outro gerente: erro = %v, quero ErrNotFound", err)
			}
		})
	}
}
