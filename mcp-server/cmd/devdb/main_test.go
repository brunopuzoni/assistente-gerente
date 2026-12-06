package main

import (
	"bytes"
	"path/filepath"
	"testing"
	"time"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/clock"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/store"
)

// Rodar o reset duas vezes precisa deixar o mesmo banco, e não falhar no
// segundo seed.
func TestResetTwice(t *testing.T) {
	path := filepath.Join(t.TempDir(), "dev.db")
	clk := clock.Fixed{T: time.Date(2026, 12, 11, 17, 30, 0, 0, time.UTC)}

	for i := range 2 {
		if err := run(t.Context(), []string{"reset", "-db", path}, &bytes.Buffer{}, clk); err != nil {
			t.Fatalf("reset %d: %v", i+1, err)
		}
	}

	db, err := store.Open(t.Context(), path)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = db.Close() }()

	var n int
	if err := db.QueryRowContext(t.Context(), `SELECT COUNT(*) FROM cases`).Scan(&n); err != nil {
		t.Fatal(err)
	}
	if n != 2 {
		t.Errorf("%d casos depois de dois resets, quero 2", n)
	}
}

func TestResetRequiresPath(t *testing.T) {
	t.Setenv("MCP_DB", "")
	if err := run(t.Context(), []string{"reset"}, &bytes.Buffer{}, clock.System{}); err == nil {
		t.Fatal("reset sem -db foi aceito")
	}
}
