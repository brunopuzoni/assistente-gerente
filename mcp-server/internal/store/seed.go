package store

import (
	"context"
	"database/sql"
	"fmt"
	"time"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/clock"
)

// Ids fixos do seed, conhecidos pela demo e pelos testes.
const (
	SeedManagerID      = "G001"
	SeedOtherManagerID = "G002"
	SeedCaseID         = "case_01"
	SeedCustomerID     = "cus_01"
	SeedPaymentID      = "pay_01"
	SeedOtherCaseID    = "case_02"
)

// ReviewWindow é o prazo fictício da análise de uma transação retida.
const ReviewWindow = 72 * time.Hour

// Seed grava o caso fictício da demo, com datas relativas ao relógio: a
// transação aparece retida há 26 horas em qualquer dia de demo. Espera um
// banco vazio e grava tudo numa transação.
func Seed(ctx context.Context, db *sql.DB, clk clock.Clock) error {
	now := clk.Now().UTC().Truncate(time.Minute)
	ago := func(d time.Duration) string { return formatTime(now.Add(-d)) }
	paidAt := now.Add(-26 * time.Hour)
	otherPaidAt := now.Add(-30 * time.Hour)

	tx, err := db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback() }()

	steps := []struct {
		query string
		rows  [][]any
	}{
		{
			`INSERT INTO managers (id, name, approval_limit_cents) VALUES (?, ?, ?)`,
			[][]any{
				{SeedManagerID, "Eduardo Moura", 1_000_000},
				{SeedOtherManagerID, "Patrícia Lima", 1_000_000},
			},
		},
		{
			`INSERT INTO customers (id, manager_id, name, account_status, segment, customer_since) VALUES (?, ?, ?, ?, ?, ?)`,
			[][]any{
				{SeedCustomerID, SeedManagerID, "Helena Duarte", "active", "Varejo", "2014-03-10"},
				{"cus_02", SeedOtherManagerID, "Marcos Teixeira", "active", "Varejo", "2019-08-21"},
			},
		},
		{
			`INSERT INTO payments (id, customer_id, amount_cents, recipient_name, paid_at, status, review_deadline) VALUES (?, ?, ?, ?, ?, ?, ?)`,
			[][]any{
				{SeedPaymentID, SeedCustomerID, 350_000, "Reformas Silva", formatTime(paidAt), "held", formatTime(paidAt.Add(ReviewWindow))},
				{"pay_02", SeedCustomerID, 18_000, "Mercado Bom Preço", ago(3 * 24 * time.Hour), "released", nil},
				{"pay_03", SeedCustomerID, 125_000, "Condomínio Jardim das Flores", ago(8 * 24 * time.Hour), "released", nil},
				{"pay_04", "cus_02", 90_000, "Oficina Rápida", formatTime(otherPaidAt), "held", formatTime(otherPaidAt.Add(ReviewWindow))},
			},
		},
		{
			`INSERT INTO payment_alerts (payment_id, kind, detail, created_at) VALUES (?, ?, ?, ?)`,
			[][]any{
				{SeedPaymentID, "new_account", "Conta de destino aberta há 4 dias", formatTime(paidAt)},
				{SeedPaymentID, "recent_disputes", "3 contestações por golpe contra a conta de destino nos últimos 7 dias", formatTime(paidAt)},
				{SeedPaymentID, "suspicious_activity_report", "Comunicação de operação suspeita COS-2026-118734 registrada pelo compliance", formatTime(paidAt)},
				{"pay_04", "recent_disputes", "2 contestações contra a conta de destino nos últimos 10 dias", formatTime(otherPaidAt)},
			},
		},
		{
			`INSERT INTO cases (id, customer_id, payment_id, status, opened_at) VALUES (?, ?, ?, ?, ?)`,
			[][]any{
				{SeedCaseID, SeedCustomerID, SeedPaymentID, "open", ago(25 * time.Hour)},
				{SeedOtherCaseID, "cus_02", "pay_04", "open", ago(29 * time.Hour)},
			},
		},
		{
			`INSERT INTO case_messages (case_id, seq, author, sent_at, text) VALUES (?, ?, ?, ?, ?)`,
			[][]any{
				{SeedCaseID, 1, "customer", ago(25*time.Hour + 12*time.Minute), "Fiz um PIX de R$ 3.500 para o pedreiro da reforma e está aparecendo \"em análise\". O que aconteceu?"},
				{SeedCaseID, 2, "app", ago(25*time.Hour + 11*time.Minute), "Entendo a preocupação. Seu PIX para Reformas Silva está em análise de segurança. A análise termina em até 72 horas, e você recebe um aviso no app quando ela for concluída."},
				{SeedCaseID, 3, "customer", ago(25*time.Hour + 8*time.Minute), "Mas eu perdi o dinheiro? Ele precisa do sinal para começar a obra amanhã."},
				{SeedCaseID, 4, "app", ago(25*time.Hour + 7*time.Minute), "O valor não foi perdido. Enquanto a análise não termina, ele não chega ao destino, e, se a transação não for aprovada, o valor volta para a sua conta. Não consigo informar o motivo da análise por aqui."},
				{SeedCaseID, 5, "customer", ago(25*time.Hour + 3*time.Minute), "Quero falar com o meu gerente."},
				{SeedCaseID, 6, "app", ago(25 * time.Hour), "Encaminhei a nossa conversa ao seu gerente. Ele atende das 9h às 18h, em dias úteis, e vai continuar o seu atendimento."},
				{SeedOtherCaseID, 1, "customer", ago(29 * time.Hour), "Meu PIX para a oficina está em análise. Quero falar com a minha gerente."},
			},
		},
	}

	for _, s := range steps {
		for _, row := range s.rows {
			if _, err := tx.ExecContext(ctx, s.query, row...); err != nil {
				return fmt.Errorf("seed: %w", err)
			}
		}
	}
	return tx.Commit()
}

// formatTime é o único formato de data gravado no banco.
func formatTime(t time.Time) string {
	return t.UTC().Format(time.RFC3339)
}
