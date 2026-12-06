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
