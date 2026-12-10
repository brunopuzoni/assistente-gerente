package tools

import (
	"encoding/json"
	"slices"
	"strings"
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

func TestGetHandoffMasksPersonalData(t *testing.T) {
	e := newEnv(t)
	e.exec(t, `INSERT INTO case_messages (case_id, seq, author, sent_at, text) VALUES (?, 7, 'customer', ?, ?)`,
		store.SeedCaseID, seedNow.Format(time.RFC3339),
		"Um rapaz ligou do banco e eu passei o código 482913. Meu CPF é 123.456.789-09.")

	out := decode[handoffOutput](t, e.call(t, store.SeedManagerID, "get_handoff",
		map[string]any{"case_id": store.SeedCaseID}))

	got := out.ForCustomer.Messages[len(out.ForCustomer.Messages)-1].Text
	want := "Um rapaz ligou do banco e eu passei o código [CÓDIGO]. Meu CPF é [CPF]."
	if got != want {
		t.Errorf("mensagem %q, quero %q", got, want)
	}
	// A conversa semeada não tem dado com formato reconhecível: sai igual.
	if first := out.ForCustomer.Messages[0].Text; first != "Fiz um PIX de R$ 3.500 para o pedreiro da reforma e está aparecendo \"em análise\". O que aconteceu?" {
		t.Errorf("a máscara mudou a primeira mensagem: %q", first)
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

// A fila traz só a carteira de quem chama, e o JSON não tem for_customer.
func TestListCases(t *testing.T) {
	e := newEnv(t)

	tests := []struct {
		manager string
		want    []domain.CaseID
	}{
		{store.SeedManagerID, []domain.CaseID{store.SeedCaseID, store.SeedRoutineCaseID, store.SeedSpareCaseID}},
		{store.SeedOtherManagerID, []domain.CaseID{store.SeedOtherCaseID}},
	}
	for _, tt := range tests {
		t.Run(tt.manager, func(t *testing.T) {
			res := e.call(t, tt.manager, "list_cases", map[string]any{})
			out := decode[caseListOutput](t, res)
			got := make([]domain.CaseID, len(out.Cases))
			for i, c := range out.Cases {
				got[i] = c.ID
			}
			if !slices.Equal(got, tt.want) {
				t.Errorf("casos = %v, quero %v", got, tt.want)
			}
			raw, err := json.Marshal(res.StructuredContent)
			if err != nil {
				t.Fatal(err)
			}
			if strings.Contains(string(raw), "for_customer") {
				t.Errorf("fila com for_customer: %s", raw)
			}
		})
	}

	out := decode[caseListOutput](t, e.call(t, store.SeedManagerID, "list_cases", map[string]any{}))
	want := caseSummaryForManager{
		Status:       domain.CaseOpen,
		OpenedAt:     seedNow.Add(-25 * time.Hour),
		CustomerName: "Helena Duarte",
		AmountCents:  350_000,
	}
	got := out.Cases[0].ForManager
	if got.Status != want.Status || got.CustomerName != want.CustomerName || got.AmountCents != want.AmountCents || !got.OpenedAt.Equal(want.OpenedAt) {
		t.Errorf("for_manager = %+v, quero %+v", got, want)
	}
}
