package tools

import (
	"fmt"
	"sync"
	"testing"

	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/store"
)

// newKey devolve um UUID fixo e diferente a cada n, para os testes serem
// reproduzíveis.
func newKey(n int) string {
	return fmt.Sprintf("00000000-0000-4000-8000-%012d", n)
}

func cancelArgs(caseID, paymentID string, key int) map[string]any {
	return map[string]any{"case_id": caseID, "payment_id": paymentID, "idempotency_key": newKey(key)}
}

func recordArgs(caseID string, key int) map[string]any {
	return map[string]any{"case_id": caseID, "outcome": "payment_cancelled", "notes": "Cliente pediu o cancelamento.", "idempotency_key": newKey(key)}
}

func (e *env) exec(t *testing.T, query string, args ...any) {
	t.Helper()
	if _, err := e.db.ExecContext(t.Context(), query, args...); err != nil {
		t.Fatal(err)
	}
}

func (e *env) count(t *testing.T, query string, args ...any) int {
	t.Helper()
	var n int
	if err := e.db.QueryRowContext(t.Context(), query, args...).Scan(&n); err != nil {
		t.Fatal(err)
	}
	return n
}

func (e *env) paymentStatus(t *testing.T, id string) domain.PaymentStatus {
	t.Helper()
	var s domain.PaymentStatus
	if err := e.db.QueryRowContext(t.Context(), `SELECT status FROM payments WHERE id = ?`, id).Scan(&s); err != nil {
		t.Fatal(err)
	}
	return s
}

func TestCancelHeldPayment(t *testing.T) {
	e := newEnv(t)

	out := decode[cancelOutput](t, e.call(t, store.SeedManagerID, "cancel_held_payment",
		cancelArgs(store.SeedCaseID, store.SeedPaymentID, 1)))

	want := cancelOutput{Outcome: domain.CancelDone, CurrentStatus: domain.PaymentCancelled}
	if out != want {
		t.Errorf("saída = %+v, quero %+v", out, want)
	}
	if got := e.paymentStatus(t, store.SeedPaymentID); got != domain.PaymentCancelled {
		t.Errorf("status no banco = %q, quero cancelled", got)
	}
	// A cliente vê a redação dela para o novo estado.
	p := decode[paymentOutput](t, e.call(t, store.SeedManagerID, "get_payment",
		map[string]any{"payment_id": store.SeedPaymentID}))
	if p.ForCustomer.StatusLabel != "Cancelada" {
		t.Errorf("status_label = %q, quero Cancelada", p.ForCustomer.StatusLabel)
	}
}

// Cada pré-condição recusa com o próprio outcome, sem mudar a transação.
func TestCancelRefusals(t *testing.T) {
	tests := []struct {
		name       string
		setup      func(t *testing.T, e *env)
		paymentID  string
		want       domain.CancelOutcome
		wantStatus domain.PaymentStatus
	}{
		{
			name:       "antifraude já liberou",
			setup:      func(t *testing.T, e *env) { releaseSeedPayment(t, e) },
			paymentID:  store.SeedPaymentID,
			want:       domain.CancelNotHeld,
			wantStatus: domain.PaymentReleased,
		},
		{
			name:       "transação da cliente, mas não a do caso",
			paymentID:  "pay_02",
			want:       domain.CancelNotInCase,
			wantStatus: domain.PaymentReleased,
		},
		{
			name: "acima da alçada",
			setup: func(t *testing.T, e *env) {
				e.exec(t, `UPDATE managers SET approval_limit_cents = 300000 WHERE id = ?`, store.SeedManagerID)
			},
			paymentID:  store.SeedPaymentID,
			want:       domain.CancelOverLimit,
			wantStatus: domain.PaymentHeld,
		},
		{
			name: "caso encerrado",
			setup: func(t *testing.T, e *env) {
				decode[recordOutput](t, e.call(t, store.SeedManagerID, "record_case", recordArgs(store.SeedCaseID, 99)))
			},
			paymentID:  store.SeedPaymentID,
			want:       domain.CancelCaseClosed,
			wantStatus: domain.PaymentHeld,
		},
		{
			// A ordem do contrato: caso encerrado vem antes da alçada.
			name: "caso encerrado e acima da alçada",
			setup: func(t *testing.T, e *env) {
				e.exec(t, `UPDATE managers SET approval_limit_cents = 300000 WHERE id = ?`, store.SeedManagerID)
				e.exec(t, `UPDATE cases SET status = 'closed' WHERE id = ?`, store.SeedCaseID)
			},
			paymentID:  store.SeedPaymentID,
			want:       domain.CancelCaseClosed,
			wantStatus: domain.PaymentHeld,
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			e := newEnv(t)
			if tt.setup != nil {
				tt.setup(t, e)
			}
			before := e.paymentStatus(t, tt.paymentID)

			out := decode[cancelOutput](t, e.call(t, store.SeedManagerID, "cancel_held_payment",
				cancelArgs(store.SeedCaseID, tt.paymentID, 1)))

			if out.Outcome != tt.want || out.CurrentStatus != tt.wantStatus {
				t.Errorf("saída = %+v, quero outcome %q e current_status %q", out, tt.want, tt.wantStatus)
			}
			if after := e.paymentStatus(t, tt.paymentID); after != before {
				t.Errorf("a recusa mudou a transação de %q para %q", before, after)
			}
			if n := e.count(t, `SELECT COUNT(*) FROM audit_log WHERE tool = 'cancel_held_payment' AND outcome = ?`, tt.want); n != 1 {
				t.Errorf("%d linhas de auditoria com %q, quero 1", n, tt.want)
			}
		})
	}
}

func releaseSeedPayment(t *testing.T, e *env) {
	t.Helper()
	if err := store.ReleaseHeldPayment(t.Context(), e.db, store.SeedPaymentID); err != nil {
		t.Fatal(err)
	}
}

// Repetir a chave devolve o primeiro resultado. Depois de um cancelamento, a
// transação já não está retida: sem a busca pela chave antes das
// pré-condições, a repetição daria not_held.
func TestCancelReplay(t *testing.T) {
	e := newEnv(t)
	args := cancelArgs(store.SeedCaseID, store.SeedPaymentID, 1)

	first := decode[cancelOutput](t, e.call(t, store.SeedManagerID, "cancel_held_payment", args))
	again := decode[cancelOutput](t, e.call(t, store.SeedManagerID, "cancel_held_payment", args))

	if first.Replayed || !again.Replayed {
		t.Errorf("replayed: primeira = %v, repetição = %v; quero false e true", first.Replayed, again.Replayed)
	}
	if again.Outcome != domain.CancelDone || again.CurrentStatus != domain.PaymentCancelled {
		t.Errorf("repetição = %+v, quero o resultado da primeira", again)
	}
	if n := e.count(t, `SELECT COUNT(*) FROM idempotency_keys`); n != 1 {
		t.Errorf("%d chaves gravadas, quero 1", n)
	}
	if n := e.count(t, `SELECT COUNT(*) FROM audit_log WHERE replayed = 1`); n != 1 {
		t.Errorf("%d repetições na auditoria, quero 1", n)
	}

	// Uma chave nova é uma ação nova, e a transação já não está retida.
	other := decode[cancelOutput](t, e.call(t, store.SeedManagerID, "cancel_held_payment",
		cancelArgs(store.SeedCaseID, store.SeedPaymentID, 2)))
	if other.Outcome != domain.CancelNotHeld || other.Replayed {
		t.Errorf("chave nova = %+v, quero not_held sem replayed", other)
	}
}

// A mesma chave com outra entrada, em outra tool ou de outro gerente é erro,
// sempre com o mesmo texto, e não aplica nada.
func TestKeyReuseIsRefused(t *testing.T) {
	e := newEnv(t)
	decode[cancelOutput](t, e.call(t, store.SeedManagerID, "cancel_held_payment",
		cancelArgs(store.SeedCaseID, store.SeedPaymentID, 1)))

	tests := []struct {
		name, sub, tool string
		args            map[string]any
	}{
		{"outra entrada", store.SeedManagerID, "cancel_held_payment", cancelArgs(store.SeedCaseID, "pay_02", 1)},
		{"outra tool", store.SeedManagerID, "record_case", recordArgs(store.SeedCaseID, 1)},
		{"outro gerente", store.SeedOtherManagerID, "cancel_held_payment", cancelArgs(store.SeedOtherCaseID, "pay_04", 1)},
	}
	var texts []string
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			res := e.call(t, tt.sub, tt.tool, tt.args)
			if !res.IsError {
				t.Fatalf("chave repetida aceita: %+v", res.StructuredContent)
			}
			texts = append(texts, errorText(res))
		})
	}
	for _, txt := range texts[1:] {
		if txt != texts[0] {
			t.Errorf("textos diferentes: %q × %q", texts[0], txt)
		}
	}
	if got := e.paymentStatus(t, "pay_04"); got != domain.PaymentHeld {
		t.Errorf("pay_04 = %q, quero held", got)
	}
	if n := e.count(t, `SELECT COUNT(*) FROM cases WHERE status = 'closed'`); n != 0 {
		t.Errorf("%d casos encerrados, quero 0", n)
	}
}

// Fora da carteira é igual a inexistente também nas tools com efeito, e não
// gasta a chave nem grava auditoria.
func TestEffectsOutsidePortfolioLookLikeNotFound(t *testing.T) {
	e := newEnv(t)

	tests := []struct {
		name                   string
		tool                   string
		otherPortfolio, absent map[string]any
	}{
		{"cancelar: caso de outra carteira", "cancel_held_payment",
			cancelArgs(store.SeedOtherCaseID, "pay_04", 1), cancelArgs("case_99", "pay_04", 2)},
		{"cancelar: transação de outra carteira", "cancel_held_payment",
			cancelArgs(store.SeedCaseID, "pay_04", 3), cancelArgs(store.SeedCaseID, "pay_99", 4)},
		{"registrar", "record_case",
			recordArgs(store.SeedOtherCaseID, 5), recordArgs("case_99", 6)},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			other := e.call(t, store.SeedManagerID, tt.tool, tt.otherPortfolio)
			absent := e.call(t, store.SeedManagerID, tt.tool, tt.absent)
			if !other.IsError || !absent.IsError {
				t.Fatalf("IsError: outra carteira = %v, inexistente = %v; quero os dois true", other.IsError, absent.IsError)
			}
			if errorText(other) != errorText(absent) {
				t.Errorf("respostas diferentes: %q × %q", errorText(other), errorText(absent))
			}
		})
	}
	if n := e.count(t, `SELECT COUNT(*) FROM idempotency_keys`) + e.count(t, `SELECT COUNT(*) FROM audit_log`); n != 0 {
		t.Errorf("%d linhas de chave ou auditoria, quero 0", n)
	}
}

func TestRecordCase(t *testing.T) {
	e := newEnv(t)

	first := decode[recordOutput](t, e.call(t, store.SeedManagerID, "record_case", recordArgs(store.SeedCaseID, 1)))
	replay := decode[recordOutput](t, e.call(t, store.SeedManagerID, "record_case", recordArgs(store.SeedCaseID, 1)))
	again := decode[recordOutput](t, e.call(t, store.SeedManagerID, "record_case", recordArgs(store.SeedCaseID, 2)))

	tests := []struct {
		name string
		got  recordOutput
		want recordOutput
	}{
		{"primeiro registro", first, recordOutput{Outcome: domain.RecordDone}},
		{"mesma chave", replay, recordOutput{Outcome: domain.RecordDone, Replayed: true}},
		{"chave nova num caso encerrado", again, recordOutput{Outcome: domain.RecordCaseClosed}},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if tt.got != tt.want {
				t.Errorf("saída = %+v, quero %+v", tt.got, tt.want)
			}
		})
	}

	h := decode[handoffOutput](t, e.call(t, store.SeedManagerID, "get_handoff", map[string]any{"case_id": store.SeedCaseID}))
	if h.ForManager.Status != domain.CaseClosed {
		t.Errorf("status do caso = %q, quero closed", h.ForManager.Status)
	}
	if n := e.count(t, `SELECT COUNT(*) FROM case_records WHERE case_id = ?`, store.SeedCaseID); n != 1 {
		t.Errorf("%d registros do caso, quero 1", n)
	}
}

// Duas tentativas ao mesmo tempo: com a mesma chave, o efeito acontece uma
// vez e a outra é a repetição; com chaves diferentes, uma cancela e a outra
// recebe not_held.
func TestConcurrentCancels(t *testing.T) {
	tests := []struct {
		name       string
		keys       [2]int
		wantDone   int
		wantReplay int
		wantHeld   int
	}{
		{"mesma chave", [2]int{1, 1}, 2, 1, 0},
		{"chaves diferentes", [2]int{1, 2}, 1, 0, 1},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			e := newEnv(t)
			results := make([]*mcp.CallToolResult, 2)
			var wg sync.WaitGroup
			for i, k := range tt.keys {
				wg.Go(func() {
					res, err := e.sessions[store.SeedManagerID].CallTool(t.Context(), &mcp.CallToolParams{
						Name:      "cancel_held_payment",
						Arguments: cancelArgs(store.SeedCaseID, store.SeedPaymentID, k),
					})
					if err != nil {
						t.Error(err)
						return
					}
					results[i] = res
				})
			}
			wg.Wait()
			if t.Failed() {
				return
			}

			// decode usa t.Fatal, que só pode rodar na goroutine do teste.
			var outs []cancelOutput
			var done, replayed, notHeld int
			for _, res := range results {
				o := decode[cancelOutput](t, res)
				outs = append(outs, o)
				switch o.Outcome {
				case domain.CancelDone:
					done++
				case domain.CancelNotHeld:
					notHeld++
				}
				if o.Replayed {
					replayed++
				}
			}
			if done != tt.wantDone || replayed != tt.wantReplay || notHeld != tt.wantHeld {
				t.Errorf("cancelled = %d, replayed = %d, not_held = %d; quero %d, %d, %d (%+v)",
					done, replayed, notHeld, tt.wantDone, tt.wantReplay, tt.wantHeld, outs)
			}
		})
	}
}

func TestEffectToolsAnnotations(t *testing.T) {
	e := newEnv(t)
	res, err := e.sessions[store.SeedManagerID].ListTools(t.Context(), nil)
	if err != nil {
		t.Fatal(err)
	}

	wantDestructive := map[string]bool{"cancel_held_payment": true, "record_case": false}
	for _, tool := range res.Tools {
		destructive, ok := wantDestructive[tool.Name]
		if !ok {
			continue
		}
		delete(wantDestructive, tool.Name)
		a := tool.Annotations
		switch {
		case a == nil:
			t.Errorf("%s sem annotations", tool.Name)
		case a.ReadOnlyHint || !a.IdempotentHint:
			t.Errorf("%s: readOnlyHint = %v, idempotentHint = %v; quero false e true", tool.Name, a.ReadOnlyHint, a.IdempotentHint)
		case a.DestructiveHint == nil || *a.DestructiveHint != destructive:
			t.Errorf("%s: destructiveHint = %v, quero %v", tool.Name, a.DestructiveHint, destructive)
		}
	}
	for name := range wantDestructive {
		t.Errorf("tool %s não registrada", name)
	}
}
