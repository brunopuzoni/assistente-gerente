package store

import (
	"errors"
	"slices"
	"testing"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/clock"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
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

// A fila tem só os casos da carteira, em ordem de chegada, e um caso
// encerrado fica no mesmo lugar.
func TestCasesListsThePortfolioInArrivalOrder(t *testing.T) {
	s := seededStore(t)
	ctx := t.Context()
	if _, err := s.db.ExecContext(ctx, `UPDATE cases SET status = 'closed' WHERE id = ?`, SeedCaseID); err != nil {
		t.Fatal(err)
	}

	tests := []struct {
		manager string
		want    []domain.CaseID
	}{
		{SeedManagerID, []domain.CaseID{SeedCaseID, SeedRoutineCaseID, SeedSpareCaseID}},
		{SeedOtherManagerID, []domain.CaseID{SeedOtherCaseID}},
		{"G999", []domain.CaseID{}},
	}
	for _, tt := range tests {
		t.Run(tt.manager, func(t *testing.T) {
			cs, err := s.Cases(ctx, tt.manager)
			if err != nil {
				t.Fatal(err)
			}
			got := make([]domain.CaseID, len(cs))
			for i, c := range cs {
				got[i] = c.ID
			}
			if !slices.Equal(got, tt.want) {
				t.Errorf("casos = %v, quero %v", got, tt.want)
			}
		})
	}

	cs, err := s.Cases(ctx, SeedManagerID)
	if err != nil {
		t.Fatal(err)
	}
	if first := cs[0]; first.Status != domain.CaseClosed || first.CustomerName != "Helena Duarte" || first.AmountCents != 350_000 {
		t.Errorf("primeiro caso = %+v, quero o case_01 encerrado, da Helena, de R$ 3.500", first)
	}
}
