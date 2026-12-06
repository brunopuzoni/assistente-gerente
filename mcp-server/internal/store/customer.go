package store

import (
	"context"
	"fmt"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
)

// Customer é a cliente.
type Customer struct {
	ID            domain.CustomerID
	Name          string
	AccountStatus domain.AccountStatus
	Segment       string
	CustomerSince string
}

// Customer devolve a cliente, se ela é da carteira do gerente.
func (s *Store) Customer(ctx context.Context, managerID string, id domain.CustomerID) (Customer, error) {
	var c Customer
	err := s.db.QueryRowContext(ctx, `
		SELECT id, name, account_status, segment, customer_since
		FROM customers
		WHERE id = ? AND manager_id = ?`,
		id, managerID,
	).Scan(&c.ID, &c.Name, &c.AccountStatus, &c.Segment, &c.CustomerSince)
	if err != nil {
		return Customer{}, notFound(fmt.Sprintf("cliente %s", id), err)
	}
	return c, nil
}
