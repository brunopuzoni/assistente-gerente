package tools

import (
	"testing"
	"time"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/store"
)

func TestGetPaymentSplitsAudiences(t *testing.T) {
	e := newEnv(t)
	deadline := seedNow.Add(-26 * time.Hour).Add(store.ReviewWindow)

	tests := []struct {
		id           domain.PaymentID
		wantLabel    string
		wantStatus   domain.PaymentStatus
		wantReason   string
		wantDeadline *time.Time
	}{
		{store.SeedPaymentID, "Em análise", domain.PaymentHeld, "Alertas registrados na conta de destino", &deadline},
		{"pay_02", "Concluída", domain.PaymentReleased, "", nil},
	}
	for _, tt := range tests {
		t.Run(string(tt.id), func(t *testing.T) {
			out := decode[paymentOutput](t, e.call(t, store.SeedManagerID, "get_payment",
				map[string]any{"payment_id": tt.id}))

			if out.ForCustomer.StatusLabel != tt.wantLabel {
				t.Errorf("status_label = %q, quero %q", out.ForCustomer.StatusLabel, tt.wantLabel)
			}
			if out.ForManager.Status != tt.wantStatus {
				t.Errorf("status = %q, quero %q", out.ForManager.Status, tt.wantStatus)
			}
			if out.ForManager.HoldReason != tt.wantReason {
				t.Errorf("hold_reason = %q, quero %q", out.ForManager.HoldReason, tt.wantReason)
			}
			switch {
			case tt.wantDeadline == nil && out.ForCustomer.ReviewDeadline != nil:
				t.Errorf("review_deadline = %v, quero ausente", out.ForCustomer.ReviewDeadline)
			case tt.wantDeadline != nil && (out.ForCustomer.ReviewDeadline == nil || !out.ForCustomer.ReviewDeadline.Equal(*tt.wantDeadline)):
				t.Errorf("review_deadline = %v, quero %v", out.ForCustomer.ReviewDeadline, tt.wantDeadline)
			}
		})
	}
}

func TestListRecentPayments(t *testing.T) {
	e := newEnv(t)

	tests := []struct {
		name      string
		args      map[string]any
		wantCount int
	}{
		{"limite padrão", map[string]any{"customer_id": store.SeedCustomerID}, 3},
		{"limite 1", map[string]any{"customer_id": store.SeedCustomerID, "limit": 1}, 1},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			out := decode[recentPaymentsOutput](t, e.call(t, store.SeedManagerID, "list_recent_payments", tt.args))
			if len(out.Payments) != tt.wantCount {
				t.Fatalf("%d transações, quero %d", len(out.Payments), tt.wantCount)
			}
			if out.Payments[0].ID != store.SeedPaymentID {
				t.Errorf("mais recente = %s, quero %s", out.Payments[0].ID, store.SeedPaymentID)
			}
		})
	}
}
