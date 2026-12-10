package tools

import (
	"context"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/redact"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/store"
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
	Messages []message `json:"messages" jsonschema:"a conversa da cliente com o app, em ordem cronológica, com CPF, cartão, códigos e outros dados de formato reconhecível trocados por marcadores como [CPF]"`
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
	sub, err := managerID(ctx, req)
	if err != nil {
		return nil, handoffOutput{}, err
	}
	c, err := h.store.Case(ctx, sub, in.CaseID)
	if err != nil {
		return nil, handoffOutput{}, toolError(ctx, h.logger, "get_handoff", err)
	}

	messages := make([]message, len(c.Messages))
	for i, m := range c.Messages {
		// A conversa vai ao LLM do agente: o dado pessoal que a cliente
		// digitou não sai daqui (ADR 0012).
		messages[i] = message{Author: m.Author, SentAt: m.SentAt.In(brt), Text: redact.Text(m.Text)}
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

type listCasesInput struct{}

type caseListOutput struct {
	Cases []caseSummary `json:"cases" jsonschema:"os casos da carteira, do encaminhado há mais tempo para o mais recente, até 50"`
}

// caseSummary não tem for_customer: a fila é do gerente, e nada dela vai à
// cliente.
type caseSummary struct {
	ID         domain.CaseID         `json:"id"`
	ForManager caseSummaryForManager `json:"for_manager"`
}

type caseSummaryForManager struct {
	Status       domain.CaseStatus `json:"status"`
	OpenedAt     time.Time         `json:"opened_at" jsonschema:"quando o app encaminhou o caso"`
	CustomerName string            `json:"customer_name"`
	AmountCents  int64             `json:"amount_cents" jsonschema:"valor da transação que motivou o caso, em centavos"`
}

func (h handlers) listCases(ctx context.Context, req *mcp.CallToolRequest, _ listCasesInput) (*mcp.CallToolResult, caseListOutput, error) {
	sub, err := managerID(ctx, req)
	if err != nil {
		return nil, caseListOutput{}, err
	}
	cs, err := h.store.Cases(ctx, sub)
	if err != nil {
		return nil, caseListOutput{}, toolError(ctx, h.logger, "list_cases", err)
	}

	out := caseListOutput{Cases: make([]caseSummary, len(cs))}
	for i, c := range cs {
		out.Cases[i] = caseSummary{
			ID: c.ID,
			ForManager: caseSummaryForManager{
				Status:       c.Status,
				OpenedAt:     c.OpenedAt.In(brt),
				CustomerName: c.CustomerName,
				AmountCents:  c.AmountCents,
			},
		}
	}
	return nil, out, nil
}

type recordInput struct {
	CaseID         domain.CaseID         `json:"case_id"`
	Outcome        domain.CaseResolution `json:"outcome" jsonschema:"o desfecho do atendimento"`
	Notes          caseNotes             `json:"notes" jsonschema:"notas do gerente, de 1 a 2.000 caracteres; não vão à cliente"`
	IdempotencyKey domain.IdempotencyKey `json:"idempotency_key" jsonschema:"UUID gerado com a proposta da ação; a nova tentativa repete o mesmo"`
}

type recordOutput struct {
	Outcome  domain.RecordOutcome `json:"outcome" jsonschema:"case_closed quando o caso já estava encerrado"`
	Replayed bool                 `json:"replayed" jsonschema:"true quando é a repetição de uma chave já usada, com o resultado da primeira chamada"`
}

func (h handlers) recordCase(ctx context.Context, req *mcp.CallToolRequest, in recordInput) (*mcp.CallToolResult, recordOutput, error) {
	sub, err := managerID(ctx, req)
	if err != nil {
		return nil, recordOutput{}, err
	}
	r, replayed, err := h.store.RecordCase(ctx, sub,
		store.RecordRequest{CaseID: in.CaseID, Outcome: in.Outcome, Notes: string(in.Notes)}, in.IdempotencyKey)
	if err != nil {
		return nil, recordOutput{}, toolError(ctx, h.logger, "record_case", err)
	}
	if r.Outcome != domain.RecordDone {
		setRefusal(ctx, string(r.Outcome))
	}
	return nil, recordOutput{Outcome: r.Outcome, Replayed: replayed}, nil
}
