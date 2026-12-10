package store

import (
	"context"
	"database/sql"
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
	c, err := lookupCase(ctx, s.db, managerID, id)
	if err != nil {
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

// CaseSummary é um caso na fila do gerente, com o que basta para escolher qual
// abrir.
type CaseSummary struct {
	ID           domain.CaseID
	Status       domain.CaseStatus
	OpenedAt     time.Time
	CustomerName string
	AmountCents  int64
}

// MaxListedCases é o teto da fila devolvida por Cases: a lista vai para uma
// tela de escolha, não para uma busca na carteira inteira.
const MaxListedCases = 50

// Cases devolve os casos da carteira do gerente, do encaminhado há mais tempo
// para o mais recente. Os encerrados ficam na lista, no mesmo lugar: a ordem
// não muda quando o gerente encerra um caso no meio da navegação.
func (s *Store) Cases(ctx context.Context, managerID string) ([]CaseSummary, error) {
	rows, err := s.db.QueryContext(ctx, `
		SELECT c.id, c.status, c.opened_at, cu.name, p.amount_cents
		FROM cases c
		JOIN customers cu ON cu.id = c.customer_id
		JOIN payments p ON p.id = c.payment_id
		WHERE cu.manager_id = ?
		ORDER BY c.opened_at, c.id
		LIMIT ?`,
		managerID, MaxListedCases,
	)
	if err != nil {
		return nil, fmt.Errorf("casos da carteira: %w", err)
	}
	defer func() { _ = rows.Close() }()

	cases := []CaseSummary{}
	for rows.Next() {
		var (
			c        CaseSummary
			openedAt string
		)
		if err := rows.Scan(&c.ID, &c.Status, &openedAt, &c.CustomerName, &c.AmountCents); err != nil {
			return nil, fmt.Errorf("casos da carteira: %w", err)
		}
		if c.OpenedAt, err = parseTime(openedAt); err != nil {
			return nil, err
		}
		cases = append(cases, c)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("casos da carteira: %w", err)
	}
	return cases, nil
}

// lookupCase é a única consulta de caso com a carteira: toda busca de caso,
// de leitura ou de efeito, passa por aqui. Devolve o caso sem a conversa.
func lookupCase(ctx context.Context, q querier, managerID string, id domain.CaseID) (Case, error) {
	var (
		c        Case
		openedAt string
	)
	err := q.QueryRowContext(ctx, `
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
	return c, nil
}

// RecordRequest é a entrada de RecordCase, sem a chave.
type RecordRequest struct {
	CaseID  domain.CaseID         `json:"case_id"`
	Outcome domain.CaseResolution `json:"outcome"`
	Notes   string                `json:"notes"`
}

func (r RecordRequest) auditRefs() (domain.CaseID, domain.PaymentID) { return r.CaseID, "" }

// RecordResult é o resultado de RecordCase. Vai gravado como a resposta da
// chave de idempotência, por isso tem tags JSON.
type RecordResult struct {
	Outcome domain.RecordOutcome `json:"outcome"`
}

func (r RecordResult) auditOutcome() string { return string(r.Outcome) }

// RecordCase registra o desfecho e encerra o caso. Um caso já encerrado dá
// case_closed, e não erro: o primeiro registro continua valendo.
func (s *Store) RecordCase(ctx context.Context, managerID string, req RecordRequest, key domain.IdempotencyKey) (RecordResult, bool, error) {
	e := effect{tool: "record_case", managerID: managerID, key: key}
	return runEffect(ctx, s, e, req, func(tx *sql.Tx, now time.Time) (RecordResult, error) {
		c, err := lookupCase(ctx, tx, managerID, req.CaseID)
		if err != nil {
			return RecordResult{}, err
		}
		if c.Status != domain.CaseOpen {
			return RecordResult{Outcome: domain.RecordCaseClosed}, nil
		}

		if _, err := tx.ExecContext(ctx, `
			INSERT INTO case_records (case_id, manager_id, outcome, notes, recorded_at)
			VALUES (?, ?, ?, ?, ?)`,
			req.CaseID, managerID, req.Outcome, req.Notes, formatTime(now),
		); err != nil {
			return RecordResult{}, fmt.Errorf("registrar caso %s: %w", req.CaseID, err)
		}
		if _, err := tx.ExecContext(ctx,
			`UPDATE cases SET status = 'closed' WHERE id = ?`, req.CaseID,
		); err != nil {
			return RecordResult{}, fmt.Errorf("encerrar caso %s: %w", req.CaseID, err)
		}
		return RecordResult{Outcome: domain.RecordDone}, nil
	})
}
