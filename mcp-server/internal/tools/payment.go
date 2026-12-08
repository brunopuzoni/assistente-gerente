package tools

import (
	"context"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/store"
)

type paymentInput struct {
	PaymentID domain.PaymentID `json:"payment_id"`
}

type recentPaymentsInput struct {
	CustomerID domain.CustomerID `json:"customer_id"`
	Limit      paymentsLimit     `json:"limit,omitempty" jsonschema:"quantas transações devolver, de 1 a 10"`
}

type paymentOutput struct {
	ID          domain.PaymentID   `json:"id"`
	ForCustomer paymentForCustomer `json:"for_customer"`
	ForManager  paymentForManager  `json:"for_manager"`
}

type paymentForCustomer struct {
	AmountCents    int64      `json:"amount_cents" jsonschema:"valor em centavos"`
	RecipientName  string     `json:"recipient_name" jsonschema:"o recebedor como apareceu à cliente no comprovante"`
	PaidAt         time.Time  `json:"paid_at"`
	StatusLabel    string     `json:"status_label" jsonschema:"o estado da transação na redação para a cliente"`
	ReviewDeadline *time.Time `json:"review_deadline,omitempty" jsonschema:"prazo da análise; só quando a transação está retida"`
}

type paymentForManager struct {
	Status     domain.PaymentStatus `json:"status"`
	HoldReason string               `json:"hold_reason,omitempty" jsonschema:"motivo da retenção, sem detalhe; só quando a transação está retida"`
}

type recentPaymentsOutput struct {
	CustomerID domain.CustomerID `json:"customer_id"`
	Payments   []paymentOutput   `json:"payments" jsonschema:"da mais recente para a mais antiga"`
}

func (h handlers) getPayment(ctx context.Context, req *mcp.CallToolRequest, in paymentInput) (*mcp.CallToolResult, paymentOutput, error) {
	sub, err := managerID(ctx, req)
	if err != nil {
		return nil, paymentOutput{}, err
	}
	p, err := h.store.Payment(ctx, sub, in.PaymentID)
	if err != nil {
		return nil, paymentOutput{}, toolError(ctx, h.logger, "get_payment", err)
	}
	return nil, toPaymentOutput(p), nil
}

func (h handlers) listRecentPayments(ctx context.Context, req *mcp.CallToolRequest, in recentPaymentsInput) (*mcp.CallToolResult, recentPaymentsOutput, error) {
	sub, err := managerID(ctx, req)
	if err != nil {
		return nil, recentPaymentsOutput{}, err
	}
	limit := in.Limit
	if limit == 0 {
		limit = defaultPaymentsLimit
	}
	ps, err := h.store.RecentPayments(ctx, sub, in.CustomerID, int(limit))
	if err != nil {
		return nil, recentPaymentsOutput{}, toolError(ctx, h.logger, "list_recent_payments", err)
	}

	out := recentPaymentsOutput{CustomerID: in.CustomerID, Payments: make([]paymentOutput, len(ps))}
	for i, p := range ps {
		out.Payments[i] = toPaymentOutput(p)
	}
	return nil, out, nil
}

// toPaymentOutput separa a transação nas duas audiências. O prazo e o motivo
// só fazem sentido enquanto a transação está retida.
func toPaymentOutput(p store.Payment) paymentOutput {
	out := paymentOutput{
		ID: p.ID,
		ForCustomer: paymentForCustomer{
			AmountCents:   p.AmountCents,
			RecipientName: p.RecipientName,
			PaidAt:        p.PaidAt.In(brt),
			StatusLabel:   domain.StatusLabel(p.Status),
		},
		ForManager: paymentForManager{Status: p.Status},
	}
	if p.Status == domain.PaymentHeld {
		if p.ReviewDeadline != nil {
			d := p.ReviewDeadline.In(brt)
			out.ForCustomer.ReviewDeadline = &d
		}
		out.ForManager.HoldReason = domain.HoldReason(p.DestinationHasAlerts)
	}
	return out
}

type cancelInput struct {
	CaseID         domain.CaseID         `json:"case_id"`
	PaymentID      domain.PaymentID      `json:"payment_id"`
	IdempotencyKey domain.IdempotencyKey `json:"idempotency_key" jsonschema:"UUID gerado com a proposta da ação; a nova tentativa repete o mesmo"`
}

type cancelOutput struct {
	Outcome       domain.CancelOutcome `json:"outcome"`
	CurrentStatus domain.PaymentStatus `json:"current_status" jsonschema:"o estado da transação depois da chamada"`
	Replayed      bool                 `json:"replayed" jsonschema:"true quando é a repetição de uma chave já usada, com o resultado da primeira chamada"`
}

func (h handlers) cancelHeldPayment(ctx context.Context, req *mcp.CallToolRequest, in cancelInput) (*mcp.CallToolResult, cancelOutput, error) {
	sub, err := managerID(ctx, req)
	if err != nil {
		return nil, cancelOutput{}, err
	}
	r, replayed, err := h.store.CancelHeldPayment(ctx, sub,
		store.CancelRequest{CaseID: in.CaseID, PaymentID: in.PaymentID}, in.IdempotencyKey)
	if err != nil {
		return nil, cancelOutput{}, toolError(ctx, h.logger, "cancel_held_payment", err)
	}
	if r.Outcome != domain.CancelDone {
		setRefusal(ctx, string(r.Outcome))
	}
	return nil, cancelOutput{Outcome: r.Outcome, CurrentStatus: r.CurrentStatus, Replayed: replayed}, nil
}
