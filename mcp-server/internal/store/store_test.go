package store

import (
	"context"
	"database/sql"
	"io/fs"
	"path/filepath"
	"testing"
)

func openMemory(t *testing.T) *sql.DB {
	t.Helper()
	db, err := Open(t.Context(), Memory)
	if err != nil {
		t.Fatalf("Open: %v", err)
	}
	t.Cleanup(func() { _ = db.Close() })
	return db
}

func TestOpenAppliesMigrations(t *testing.T) {
	db := openMemory(t)

	for _, table := range []string{"managers", "customers", "payments", "payment_alerts", "cases", "case_messages", "case_records", "idempotency_keys", "audit_log"} {
		t.Run(table, func(t *testing.T) {
			var n int
			err := db.QueryRowContext(t.Context(),
				`SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = ?`, table,
			).Scan(&n)
			if err != nil {
				t.Fatal(err)
			}
			if n != 1 {
				t.Errorf("tabela %s não existe", table)
			}
		})
	}
}

func TestMigrateTwiceAppliesOnce(t *testing.T) {
	db := openMemory(t)

	if err := migrate(t.Context(), db); err != nil {
		t.Fatalf("segunda migração: %v", err)
	}
	entries, err := fs.ReadDir(migrations, "migrations")
	if err != nil {
		t.Fatal(err)
	}
	if got := countMigrations(t.Context(), t, db); got != len(entries) {
		t.Errorf("schema_migrations tem %d linhas, quero %d", got, len(entries))
	}
}

func TestForeignKeysAreEnforced(t *testing.T) {
	db := openMemory(t)

	_, err := db.ExecContext(t.Context(),
		`INSERT INTO customers (id, manager_id, name, account_status, segment, customer_since)
		 VALUES ('cus_x', 'G999', 'Sem gerente', 'active', 'Varejo', '2020-01-01')`)
	if err == nil {
		t.Fatal("cliente com gerente inexistente foi aceito")
	}
}

func TestOpenFileUsesWAL(t *testing.T) {
	path := filepath.Join(t.TempDir(), "test.db")
	db, err := Open(t.Context(), path)
	if err != nil {
		t.Fatalf("Open: %v", err)
	}
	defer func() { _ = db.Close() }()

	var mode string
	if err := db.QueryRowContext(t.Context(), `PRAGMA journal_mode`).Scan(&mode); err != nil {
		t.Fatal(err)
	}
	if mode != "wal" {
		t.Errorf("journal_mode = %q, quero wal", mode)
	}
}

func countMigrations(ctx context.Context, t *testing.T, db *sql.DB) int {
	t.Helper()
	var n int
	if err := db.QueryRowContext(ctx, `SELECT COUNT(*) FROM schema_migrations`).Scan(&n); err != nil {
		t.Fatal(err)
	}
	return n
}

// A auditoria só aceita INSERT: o banco recusa alterar ou apagar uma linha.
func TestAuditLogIsAppendOnly(t *testing.T) {
	db := openMemory(t)
	if _, err := db.ExecContext(t.Context(), `
		INSERT INTO audit_log (created_at, manager_id, tool, case_id, idempotency_key, outcome, replayed)
		VALUES ('2026-12-11T17:30:00Z', 'G001', 'record_case', 'case_01', 'k', 'recorded', 0)`); err != nil {
		t.Fatal(err)
	}

	for _, q := range []string{
		`UPDATE audit_log SET outcome = 'case_closed'`,
		`DELETE FROM audit_log`,
	} {
		t.Run(q, func(t *testing.T) {
			if _, err := db.ExecContext(t.Context(), q); err == nil {
				t.Fatal("o banco aceitou mudar a auditoria")
			}
		})
	}
}
