package store

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
)

// ErrKeyReused é a mesma chave de idempotência com outra entrada, outra tool
// ou outro gerente. O texto é o mesmo nos três casos, para não dizer a quem
// pertence a chave.
var ErrKeyReused = errors.New("chave de idempotência já usada com outra entrada")

// effect identifica uma chamada com efeito: quem chama, qual tool e com qual
// chave.
type effect struct {
	tool      string
	managerID string
	key       domain.IdempotencyKey
}

// request é a entrada de uma ação com efeito, sem a chave. É ela que entra no
// hash da idempotência. O conjunto fechado de tipos deixa claro o que pode ser
// comparado, e auditRefs dá à auditoria os ids da ação.
type request interface {
	CancelRequest | RecordRequest
	auditRefs() (domain.CaseID, domain.PaymentID)
}

// auditable é o resultado de uma ação com efeito, que sabe o outcome a gravar
// na auditoria.
type auditable interface {
	auditOutcome() string
}

// runEffect aplica a ação uma vez por chave, numa transação que também grava a
// chave, a resposta e a linha de auditoria. Ou tudo entra, ou nada entra.
//
// A chave é buscada antes de apply, ou seja, antes das pré-condições: repetir
// um cancelamento que deu certo devolve cancelled, e não not_held. Um erro de
// apply (não encontrado, falha do banco) desfaz a transação e não consome a
// chave.
//
// O instante é lido uma vez e passado a apply: tudo o que a transação grava
// (o efeito, a chave e a auditoria) leva o mesmo horário.
func runEffect[Req request, R auditable](ctx context.Context, s *Store, e effect, req Req, apply func(tx *sql.Tx, now time.Time) (R, error)) (result R, replayed bool, err error) {
	hash, err := requestHash(e.tool, req)
	if err != nil {
		return result, false, err
	}

	// O DSN abre toda transação com BEGIN IMMEDIATE: o lock de escrita vem
	// antes da busca pela chave. Duas chamadas com a mesma chave ao mesmo
	// tempo viram uma fila, e a segunda já encontra a chave gravada.
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return result, false, fmt.Errorf("%s: abrir transação: %w", e.tool, err)
	}
	defer func() { _ = tx.Rollback() }()
	// Lido depois do BEGIN, que pode esperar o lock: o horário é o da
	// transação que de fato grava.
	now := s.clock.Now()

	var gotManager, gotHash, response string
	err = tx.QueryRowContext(ctx, `
		SELECT manager_id, request_hash, response FROM idempotency_keys
		WHERE idempotency_key = ?`, e.key,
	).Scan(&gotManager, &gotHash, &response)
	switch {
	case err == nil:
		if gotManager != e.managerID || gotHash != hash {
			return result, false, ErrKeyReused
		}
		if err := json.Unmarshal([]byte(response), &result); err != nil {
			return result, false, fmt.Errorf("%s: resposta gravada da chave %s: %w", e.tool, e.key, err)
		}
		replayed = true
	case errors.Is(err, sql.ErrNoRows):
		if result, err = apply(tx, now); err != nil {
			return result, false, err
		}
		raw, err := json.Marshal(result)
		if err != nil {
			return result, false, fmt.Errorf("%s: gravar resposta: %w", e.tool, err)
		}
		if _, err := tx.ExecContext(ctx, `
			INSERT INTO idempotency_keys (idempotency_key, manager_id, tool, request_hash, response, created_at)
			VALUES (?, ?, ?, ?, ?, ?)`,
			e.key, e.managerID, e.tool, hash, string(raw), formatTime(now),
		); err != nil {
			return result, false, fmt.Errorf("%s: gravar chave: %w", e.tool, err)
		}
	default:
		return result, false, fmt.Errorf("%s: buscar chave: %w", e.tool, err)
	}

	caseID, payment := req.auditRefs()
	paymentID := sql.NullString{String: string(payment), Valid: payment != ""}
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO audit_log (created_at, manager_id, tool, case_id, payment_id, idempotency_key, outcome, replayed)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
		formatTime(now), e.managerID, e.tool, caseID, paymentID, e.key, result.auditOutcome(), replayed,
	); err != nil {
		return result, false, fmt.Errorf("%s: gravar auditoria: %w", e.tool, err)
	}
	if err := tx.Commit(); err != nil {
		return result, false, fmt.Errorf("%s: confirmar transação: %w", e.tool, err)
	}
	return result, replayed, nil
}

// requestHash identifica a tool e a entrada. A tool entra no hash para que a
// mesma chave numa tool diferente também seja recusada.
func requestHash[Req request](tool string, req Req) (string, error) {
	raw, err := json.Marshal(req)
	if err != nil {
		return "", fmt.Errorf("%s: hash da entrada: %w", tool, err)
	}
	sum := sha256.Sum256(append([]byte(tool+"\n"), raw...))
	return hex.EncodeToString(sum[:]), nil
}
