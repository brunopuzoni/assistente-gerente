package tools

import (
	"encoding/json"
	"testing"
	"time"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/store"
)

func TestGetHandoff(t *testing.T) {
	e := newEnv(t)
	out := decode[handoffOutput](t, e.call(t, store.SeedManagerID, "get_handoff",
		map[string]any{"case_id": store.SeedCaseID}))

	if got := len(out.ForCustomer.Messages); got != 6 {
		t.Errorf("%d mensagens, quero 6", got)
	}
	if first := out.ForCustomer.Messages[0]; first.Author != domain.AuthorCustomer {
		t.Errorf("primeira mensagem de %q, quero customer", first.Author)
	}
	want := handoffForManager{
		Status:     domain.CaseOpen,
		OpenedAt:   seedNow.Add(-25 * time.Hour),
		CustomerID: store.SeedCustomerID,
		PaymentID:  store.SeedPaymentID,
	}
	got := out.ForManager
	if got.Status != want.Status || got.CustomerID != want.CustomerID || got.PaymentID != want.PaymentID || !got.OpenedAt.Equal(want.OpenedAt) {
		t.Errorf("for_manager = %+v, quero %+v", got, want)
	}
}

func TestDatesAreInBrasiliaTime(t *testing.T) {
	e := newEnv(t)
	res := e.call(t, store.SeedManagerID, "get_handoff", map[string]any{"case_id": store.SeedCaseID})

	raw, err := json.Marshal(res.StructuredContent)
	if err != nil {
		t.Fatal(err)
	}
	var out struct {
		ForManager struct {
			OpenedAt string `json:"opened_at"`
		} `json:"for_manager"`
	}
	if err := json.Unmarshal(raw, &out); err != nil {
		t.Fatal(err)
	}
	if want := "2026-12-10T13:30:00-03:00"; out.ForManager.OpenedAt != want {
		t.Errorf("opened_at = %q, quero %q", out.ForManager.OpenedAt, want)
	}
}
