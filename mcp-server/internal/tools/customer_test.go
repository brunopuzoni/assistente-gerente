package tools

import (
	"testing"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/store"
)

func TestGetCustomer(t *testing.T) {
	e := newEnv(t)
	out := decode[customerOutput](t, e.call(t, store.SeedManagerID, "get_customer",
		map[string]any{"customer_id": store.SeedCustomerID}))

	want := customerOutput{
		ID:          store.SeedCustomerID,
		ForCustomer: customerForCustomer{Name: "Helena Duarte", AccountStatus: domain.AccountActive},
		ForManager:  customerForManager{Segment: "Varejo", CustomerSince: "2014-03-10"},
	}
	if out != want {
		t.Errorf("get_customer = %+v, quero %+v", out, want)
	}
}
