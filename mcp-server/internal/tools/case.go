package tools

import (
	"context"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
)

type caseInput struct {
	CaseID domain.CaseID `json:"case_id" jsonschema:"id do atendimento, recebido na partida do agente"`
}

type handoffOutput struct {
	ID          domain.CaseID      `json:"id"`
	ForCustomer handoffForCustomer `json:"for_customer"`
	ForManager  handoffForManager  `json:"for_manager"`
}

type handoffForCustomer struct {
	Messages []message `json:"messages" jsonschema:"a conversa da cliente com o app, em ordem cronológica"`
}

type message struct {
	Author domain.MessageAuthor `json:"author"`
	SentAt time.Time            `json:"sent_at"`
	Text   string               `json:"text"`
}

type handoffForManager struct {
	Status     domain.CaseStatus `json:"status"`
	OpenedAt   time.Time         `json:"opened_at" jsonschema:"quando o app encaminhou o caso"`
	CustomerID domain.CustomerID `json:"customer_id"`
	PaymentID  domain.PaymentID  `json:"payment_id" jsonschema:"a transação que motivou o caso"`
}

func (h handlers) getHandoff(ctx context.Context, req *mcp.CallToolRequest, in caseInput) (*mcp.CallToolResult, handoffOutput, error) {
	sub, err := managerID(req)
	if err != nil {
		return nil, handoffOutput{}, err
	}
	c, err := h.store.Case(ctx, sub, in.CaseID)
	if err != nil {
		return nil, handoffOutput{}, toolError(ctx, h.logger, "get_handoff", err)
	}

	messages := make([]message, len(c.Messages))
	for i, m := range c.Messages {
		messages[i] = message{Author: m.Author, SentAt: m.SentAt.In(brt), Text: m.Text}
	}
	return nil, handoffOutput{
		ID:          c.ID,
		ForCustomer: handoffForCustomer{Messages: messages},
		ForManager: handoffForManager{
			Status:     c.Status,
			OpenedAt:   c.OpenedAt.In(brt),
			CustomerID: c.CustomerID,
			PaymentID:  c.PaymentID,
		},
	}, nil
}
