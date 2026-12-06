package store

import (
	"context"
	"fmt"
	"time"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
)

// Case é um atendimento encaminhado pelo app, com a conversa.
type Case struct {
	ID         domain.CaseID
	CustomerID domain.CustomerID
	PaymentID  domain.PaymentID
	Status     domain.CaseStatus
	OpenedAt   time.Time
	Messages   []Message
}

// Message é uma mensagem da conversa da cliente com o app.
type Message struct {
	Author domain.MessageAuthor
	SentAt time.Time
	Text   string
}

// Case devolve o atendimento com a conversa em ordem.
func (s *Store) Case(ctx context.Context, managerID string, id domain.CaseID) (Case, error) {
	var (
		c        Case
		openedAt string
	)
	err := s.db.QueryRowContext(ctx, `
		SELECT c.id, c.customer_id, c.payment_id, c.status, c.opened_at
		FROM cases c
		JOIN customers cu ON cu.id = c.customer_id
		WHERE c.id = ? AND cu.manager_id = ?`,
		id, managerID,
	).Scan(&c.ID, &c.CustomerID, &c.PaymentID, &c.Status, &openedAt)
	if err != nil {
		return Case{}, notFound(fmt.Sprintf("caso %s", id), err)
	}
	if c.OpenedAt, err = parseTime(openedAt); err != nil {
		return Case{}, err
	}

	rows, err := s.db.QueryContext(ctx, `
		SELECT author, sent_at, text FROM case_messages
		WHERE case_id = ? ORDER BY seq`, id)
	if err != nil {
		return Case{}, fmt.Errorf("mensagens do caso %s: %w", id, err)
	}
	defer func() { _ = rows.Close() }()

	c.Messages = []Message{}
	for rows.Next() {
		var (
			m      Message
			sentAt string
		)
		if err := rows.Scan(&m.Author, &sentAt, &m.Text); err != nil {
			return Case{}, fmt.Errorf("mensagens do caso %s: %w", id, err)
		}
		if m.SentAt, err = parseTime(sentAt); err != nil {
			return Case{}, err
		}
		c.Messages = append(c.Messages, m)
	}
	if err := rows.Err(); err != nil {
		return Case{}, fmt.Errorf("mensagens do caso %s: %w", id, err)
	}
	return c, nil
}
