package tools

import (
	"context"

	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
)

type customerInput struct {
	CustomerID domain.CustomerID `json:"customer_id"`
}

type customerOutput struct {
	ID          domain.CustomerID   `json:"id"`
	ForCustomer customerForCustomer `json:"for_customer"`
	ForManager  customerForManager  `json:"for_manager"`
}

type customerForCustomer struct {
	Name          string               `json:"name"`
	AccountStatus domain.AccountStatus `json:"account_status"`
}

type customerForManager struct {
	Segment       string `json:"segment"`
	CustomerSince string `json:"customer_since" jsonschema:"data no formato AAAA-MM-DD"`
}

func (h handlers) getCustomer(ctx context.Context, req *mcp.CallToolRequest, in customerInput) (*mcp.CallToolResult, customerOutput, error) {
	sub, err := managerID(ctx, req)
	if err != nil {
		return nil, customerOutput{}, err
	}
	c, err := h.store.Customer(ctx, sub, in.CustomerID)
	if err != nil {
		return nil, customerOutput{}, toolError(ctx, h.logger, "get_customer", err)
	}
	return nil, customerOutput{
		ID:          c.ID,
		ForCustomer: customerForCustomer{Name: c.Name, AccountStatus: c.AccountStatus},
		ForManager:  customerForManager{Segment: c.Segment, CustomerSince: c.CustomerSince},
	}, nil
}
