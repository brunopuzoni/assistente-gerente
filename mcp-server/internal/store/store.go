// Package store guarda os sistemas simulados do atendimento em SQLite.
package store

import (
	"context"
	"database/sql"
	"embed"
	"errors"
	"fmt"
	"io/fs"
	"net/url"
	"strings"
	"time"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/clock"

	// Registra o driver "sqlite" (Go puro, sem CGO).
	_ "modernc.org/sqlite"
)

// Memory abre um banco em memória, novo a cada Open. Serve para os testes.
const Memory = ":memory:"

// ErrNotFound vale tanto para o que não existe quanto para o que está fora da
// carteira do gerente: quem chama não consegue distinguir os dois casos.
var ErrNotFound = errors.New("não encontrado")

// Store lê e altera os sistemas simulados. Toda operação recebe o gerente e só
// alcança o que está na carteira dele.
type Store struct {
	db    *sql.DB
	clock clock.Clock
}

// New cria um Store sobre um banco já aberto com Open. O relógio data o que as
// ações com efeito gravam.
func New(db *sql.DB, clk clock.Clock) *Store {
	return &Store{db: db, clock: clk}
}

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

// querier é o que *sql.DB e *sql.Tx têm em comum para ler uma linha. As
// buscas com a carteira servem tanto às tools de leitura, com o banco, quanto
// às com efeito, dentro da transação.
type querier interface {
	QueryRowContext(ctx context.Context, query string, args ...any) *sql.Row
}

// notFound troca sql.ErrNoRows por ErrNotFound e dá contexto às outras falhas.
func notFound(what string, err error) error {
	if errors.Is(err, sql.ErrNoRows) {
		return ErrNotFound
	}
	return fmt.Errorf("buscar %s: %w", what, err)
}

// formatTime é o único formato de data gravado no banco.
func formatTime(t time.Time) string {
	return t.UTC().Format(time.RFC3339)
}

// parseTime lê o formato gravado por formatTime.
func parseTime(s string) (time.Time, error) {
	t, err := time.Parse(time.RFC3339, s)
	if err != nil {
		return time.Time{}, fmt.Errorf("data inválida no banco %q: %w", s, err)
	}
	return t, nil
}
