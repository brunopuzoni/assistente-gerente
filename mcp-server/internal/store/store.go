// Package store guarda os sistemas simulados do atendimento em SQLite.
package store

import (
	"context"
	"database/sql"
	"embed"
	"fmt"
	"io/fs"
	"net/url"
	"strings"

	// Registra o driver "sqlite" (Go puro, sem CGO).
	_ "modernc.org/sqlite"
)

// Memory abre um banco em memória, novo a cada Open. Serve para os testes.
const Memory = ":memory:"

//go:embed migrations/*.sql
var migrations embed.FS

// Open abre o banco em path e aplica as migrações pendentes.
func Open(ctx context.Context, path string) (*sql.DB, error) {
	q := url.Values{}
	q.Add("_pragma", "foreign_keys(1)")
	// Com mais de uma conexão, uma escrita espera a outra em vez de falhar
	// na hora com "database is locked".
	q.Add("_pragma", "busy_timeout(5000)")
	// Começar toda transação já com o lock de escrita evita o impasse de duas
	// transações que leram e depois tentam escrever: no modo padrão, uma delas
	// falha sem esperar o busy_timeout.
	q.Set("_txlock", "immediate")
	if path != Memory {
		// Leituras não bloqueiam a escrita, e a escrita não bloqueia leituras.
		q.Add("_pragma", "journal_mode(WAL)")
	}

	db, err := sql.Open("sqlite", "file:"+path+"?"+q.Encode())
	if err != nil {
		return nil, fmt.Errorf("abrir banco %s: %w", path, err)
	}
	if path == Memory {
		// Cada conexão nova teria o próprio banco em memória, vazio.
		db.SetMaxOpenConns(1)
	}
	if err := migrate(ctx, db); err != nil {
		_ = db.Close()
		return nil, err
	}
	return db, nil
}

func migrate(ctx context.Context, db *sql.DB) error {
	if _, err := db.ExecContext(ctx, `CREATE TABLE IF NOT EXISTS schema_migrations (
		version    TEXT PRIMARY KEY,
		applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
	)`); err != nil {
		return fmt.Errorf("criar schema_migrations: %w", err)
	}

	// ReadDir devolve os arquivos em ordem de nome, e o prefixo numérico
	// garante a ordem de aplicação.
	entries, err := fs.ReadDir(migrations, "migrations")
	if err != nil {
		return fmt.Errorf("listar migrações: %w", err)
	}
	for _, e := range entries {
		version := strings.TrimSuffix(e.Name(), ".sql")
		if err := applyMigration(ctx, db, version); err != nil {
			return fmt.Errorf("migração %s: %w", version, err)
		}
	}
	return nil
}

// applyMigration aplica uma migração numa transação: ou ela entra inteira, com
// o registro em schema_migrations, ou não entra.
func applyMigration(ctx context.Context, db *sql.DB, version string) error {
	tx, err := db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback() }()

	var applied int
	if err := tx.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM schema_migrations WHERE version = ?`, version,
	).Scan(&applied); err != nil {
		return err
	}
	if applied > 0 {
		return nil
	}

	script, err := migrations.ReadFile("migrations/" + version + ".sql")
	if err != nil {
		return err
	}
	if _, err := tx.ExecContext(ctx, string(script)); err != nil {
		return err
	}
	if _, err := tx.ExecContext(ctx,
		`INSERT INTO schema_migrations (version) VALUES (?)`, version,
	); err != nil {
		return err
	}
	return tx.Commit()
}
