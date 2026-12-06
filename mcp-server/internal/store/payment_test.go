package store

import (
	"testing"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
)

func TestPaymentReportsOnlyThatAlertsExist(t *testing.T) {
	s := seededStore(t)

	tests := []struct {
		id         domain.PaymentID
		wantAlerts bool
	}{
		{SeedPaymentID, true},
		{"pay_02", false},
	}
	for _, tt := range tests {
		t.Run(string(tt.id), func(t *testing.T) {
			p, err := s.Payment(t.Context(), SeedManagerID, tt.id)
			if err != nil {
				t.Fatal(err)
			}
			if p.DestinationHasAlerts != tt.wantAlerts {
				t.Errorf("DestinationHasAlerts = %v, quero %v", p.DestinationHasAlerts, tt.wantAlerts)
			}
		})
	}
}

func TestRecentPaymentsNewestFirst(t *testing.T) {
	s := seededStore(t)

	ps, err := s.RecentPayments(t.Context(), SeedManagerID, SeedCustomerID, 2)
	if err != nil {
		t.Fatal(err)
	}
	if len(ps) != 2 {
		t.Fatalf("%d transações, quero 2 (o limite)", len(ps))
	}
	if !ps[0].PaidAt.After(ps[1].PaidAt) {
		t.Errorf("ordem errada: %s antes de %s", ps[0].PaidAt, ps[1].PaidAt)
	}
	if ps[0].ID != SeedPaymentID {
		t.Errorf("mais recente = %s, quero %s", ps[0].ID, SeedPaymentID)
	}
}
