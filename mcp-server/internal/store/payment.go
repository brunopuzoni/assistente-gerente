package store

import (
	"context"
	"database/sql"
	"fmt"
	"time"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
)

// Payment é uma transação da cliente. Dos alertas da conta de destino, que
// são restritos, só sai daqui se eles existem.
type Payment struct {
	ID                   domain.PaymentID
	AmountCents          int64
	RecipientName        string
	PaidAt               time.Time
	Status               domain.PaymentStatus
	ReviewDeadline       *time.Time
	DestinationHasAlerts bool
}

// paymentColumns lê a transação e, do restrito, só a existência de alertas.
// Nenhuma query de leitura seleciona o detail dos alertas.
const paymentColumns = `
	p.id, p.amount_cents, p.recipient_name, p.paid_at, p.status, p.review_deadline,
	EXISTS (SELECT 1 FROM payment_alerts a WHERE a.payment_id = p.id)`

// Payment devolve a transação, se a pagadora é da carteira do gerente.
func (s *Store) Payment(ctx context.Context, managerID string, id domain.PaymentID) (Payment, error) {
	row := s.db.QueryRowContext(ctx, `
		SELECT `+paymentColumns+`
		FROM payments p
		JOIN customers cu ON cu.id = p.customer_id
		WHERE p.id = ? AND cu.manager_id = ?`,
		id, managerID,
	)
	p, err := scanPayment(row)
	if err != nil {
		return Payment{}, notFound(fmt.Sprintf("transação %s", id), err)
	}
	return p, nil
}

// RecentPayments devolve as transações mais recentes da cliente, da mais nova
// para a mais antiga. Cliente fora da carteira dá ErrNotFound, e não uma
// lista vazia, para não confirmar que ela existe.
func (s *Store) RecentPayments(ctx context.Context, managerID string, customerID domain.CustomerID, limit int) ([]Payment, error) {
	if _, err := s.Customer(ctx, managerID, customerID); err != nil {
		return nil, err
	}
	rows, err := s.db.QueryContext(ctx, `
		SELECT `+paymentColumns+`
		FROM payments p
		WHERE p.customer_id = ?
		ORDER BY p.paid_at DESC
		LIMIT ?`,
		customerID, limit,
	)
	if err != nil {
		return nil, fmt.Errorf("transações da cliente %s: %w", customerID, err)
	}
	defer func() { _ = rows.Close() }()

	payments := []Payment{}
	for rows.Next() {
		p, err := scanPayment(rows)
		if err != nil {
			return nil, fmt.Errorf("transações da cliente %s: %w", customerID, err)
		}
		payments = append(payments, p)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("transações da cliente %s: %w", customerID, err)
	}
	return payments, nil
}

// scanner é o que *sql.Row e *sql.Rows têm em comum.
type scanner interface {
	Scan(dest ...any) error
}

func scanPayment(sc scanner) (Payment, error) {
	var (
		p        Payment
		paidAt   string
		deadline sql.NullString
	)
	if err := sc.Scan(&p.ID, &p.AmountCents, &p.RecipientName, &paidAt, &p.Status, &deadline, &p.DestinationHasAlerts); err != nil {
		return Payment{}, err
	}
	var err error
	if p.PaidAt, err = parseTime(paidAt); err != nil {
		return Payment{}, err
	}
	if deadline.Valid {
		d, err := parseTime(deadline.String)
		if err != nil {
			return Payment{}, err
		}
		p.ReviewDeadline = &d
	}
	return p, nil
}

// CancelResult é o resultado de CancelHeldPayment. Vai gravado como a resposta
// da chave de idempotência, por isso tem tags JSON.
type CancelResult struct {
	Outcome domain.CancelOutcome `json:"outcome"`
	// CurrentStatus é o estado da transação depois da chamada. Numa recusa, é
	// o estado real, por exemplo released se o antifraude já liberou.
	CurrentStatus domain.PaymentStatus `json:"current_status"`
}

func (r CancelResult) auditOutcome() string { return string(r.Outcome) }

// CancelHeldPayment cancela a transação retida do caso, com as pré-condições
// na ordem do contrato. A carteira vem primeiro, para que nenhuma recusa
// revele um dado de outra carteira. O replayed diz se a chave já tinha sido
// usada; aí o resultado é o da primeira chamada.
func (s *Store) CancelHeldPayment(ctx context.Context, managerID string, caseID domain.CaseID, paymentID domain.PaymentID, key domain.IdempotencyKey) (CancelResult, bool, error) {
	e := effect{
		tool:      "cancel_held_payment",
		managerID: managerID,
		key:       key,
		caseID:    caseID,
		paymentID: paymentID,
		input: struct {
			CaseID    domain.CaseID    `json:"case_id"`
			PaymentID domain.PaymentID `json:"payment_id"`
		}{caseID, paymentID},
	}
	return runEffect(ctx, s, e, func(tx *sql.Tx) (CancelResult, error) {
		var (
			caseStatus   domain.CaseStatus
			caseCustomer domain.CustomerID
			casePayment  domain.PaymentID
		)
		err := tx.QueryRowContext(ctx, `
			SELECT c.status, c.customer_id, c.payment_id
			FROM cases c
			JOIN customers cu ON cu.id = c.customer_id
			WHERE c.id = ? AND cu.manager_id = ?`,
			caseID, managerID,
		).Scan(&caseStatus, &caseCustomer, &casePayment)
		if err != nil {
			return CancelResult{}, notFound(fmt.Sprintf("caso %s", caseID), err)
		}

		var (
			payCustomer domain.CustomerID
			amount      int64
			status      domain.PaymentStatus
			limit       int64
		)
		err = tx.QueryRowContext(ctx, `
			SELECT p.customer_id, p.amount_cents, p.status, m.approval_limit_cents
			FROM payments p
			JOIN customers cu ON cu.id = p.customer_id
			JOIN managers m ON m.id = cu.manager_id
			WHERE p.id = ? AND cu.manager_id = ?`,
			paymentID, managerID,
		).Scan(&payCustomer, &amount, &status, &limit)
		if err != nil {
			return CancelResult{}, notFound(fmt.Sprintf("transação %s", paymentID), err)
		}

		refuse := func(o domain.CancelOutcome) (CancelResult, error) {
			return CancelResult{Outcome: o, CurrentStatus: status}, nil
		}
		switch {
		case caseStatus != domain.CaseOpen:
			return refuse(domain.CancelCaseClosed)
		// A titularidade é o atendimento aberto com a titular sobre este
		// pagamento: a transação do caso, paga pela cliente do caso.
		case casePayment != paymentID || payCustomer != caseCustomer:
			return refuse(domain.CancelNotInCase)
		case amount > limit:
			return refuse(domain.CancelOverLimit)
		}

		// A condição no UPDATE é a garantia de estado, e não a leitura acima.
		// Aqui o lock de escrita já impede outra escrita no meio, mas é esta
		// forma que continua certa contra um sistema de pagamentos de verdade,
		// em que o antifraude pode liberar a transação a qualquer instante.
		res, err := tx.ExecContext(ctx,
			`UPDATE payments SET status = 'cancelled' WHERE id = ? AND status = 'held'`, paymentID)
		if err != nil {
			return CancelResult{}, fmt.Errorf("cancelar transação %s: %w", paymentID, err)
		}
		n, err := res.RowsAffected()
		if err != nil {
			return CancelResult{}, fmt.Errorf("cancelar transação %s: %w", paymentID, err)
		}
		if n == 0 {
			return refuse(domain.CancelNotHeld)
		}
		return CancelResult{Outcome: domain.CancelDone, CurrentStatus: domain.PaymentCancelled}, nil
	})
}

// ReleaseHeldPayment simula o antifraude liberando a transação retida. Não é
// uma tool, e sim um comando de desenvolvimento: o agente nunca deveria
// conseguir liberar uma transação.
func ReleaseHeldPayment(ctx context.Context, db *sql.DB, id domain.PaymentID) error {
	res, err := db.ExecContext(ctx,
		`UPDATE payments SET status = 'released' WHERE id = ? AND status = 'held'`, id)
	if err != nil {
		return fmt.Errorf("liberar transação %s: %w", id, err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("liberar transação %s: %w", id, err)
	}
	if n == 0 {
		return fmt.Errorf("liberar transação %s: não existe ou não está retida", id)
	}
	return nil
}
