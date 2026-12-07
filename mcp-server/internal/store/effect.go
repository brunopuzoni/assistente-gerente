package store

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
)

// ErrKeyReused é a mesma chave de idempotência com outra entrada, outra tool
// ou outro gerente. O texto é o mesmo nos três casos, para não dizer a quem
// pertence a chave.
var ErrKeyReused = errors.New("chave de idempotência já usada com outra entrada")

// effect descreve uma chamada com efeito para a idempotência e a auditoria.
type effect struct {
	tool      string
	managerID string
	key       domain.IdempotencyKey
	caseID    domain.CaseID
	paymentID domain.PaymentID // vazio quando a ação não é sobre uma transação
	// input é a entrada sem a chave. Entra no hash, então precisa ser uma
	// struct: o JSON de uma struct sai sempre com os campos na mesma ordem.
	input any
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
func runEffect[R auditable](ctx context.Context, s *Store, e effect, apply func(*sql.Tx) (R, error)) (result R, replayed bool, err error) {
	hash, err := requestHash(e.tool, e.input)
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
		if result, err = apply(tx); err != nil {
			return result, false, err
		}
		raw, err := json.Marshal(result)
		if err != nil {
			return result, false, fmt.Errorf("%s: gravar resposta: %w", e.tool, err)
		}
		if _, err := tx.ExecContext(ctx, `
			INSERT INTO idempotency_keys (idempotency_key, manager_id, tool, request_hash, response, created_at)
			VALUES (?, ?, ?, ?, ?, ?)`,
			e.key, e.managerID, e.tool, hash, string(raw), formatTime(s.clock.Now()),
		); err != nil {
			return result, false, fmt.Errorf("%s: gravar chave: %w", e.tool, err)
		}
	default:
		return result, false, fmt.Errorf("%s: buscar chave: %w", e.tool, err)
	}

	paymentID := sql.NullString{String: string(e.paymentID), Valid: e.paymentID != ""}
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO audit_log (created_at, manager_id, tool, case_id, payment_id, idempotency_key, outcome, replayed)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
		formatTime(s.clock.Now()), e.managerID, e.tool, e.caseID, paymentID, e.key, result.auditOutcome(), replayed,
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
func requestHash(tool string, input any) (string, error) {
	raw, err := json.Marshal(input)
	if err != nil {
		return "", fmt.Errorf("%s: hash da entrada: %w", tool, err)
	}
	sum := sha256.Sum256(append([]byte(tool+"\n"), raw...))
	return hex.EncodeToString(sum[:]), nil
}
