package store

import (
	"testing"
	"time"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/clock"
)

var seedNow = time.Date(2026, 12, 11, 17, 30, 0, 0, time.UTC)

func TestSeedDatesFollowTheClock(t *testing.T) {
	db := openMemory(t)
	if err := Seed(t.Context(), db, clock.Fixed{T: seedNow}); err != nil {
		t.Fatalf("Seed: %v", err)
	}

	var paidAt, deadline, status string
	err := db.QueryRowContext(t.Context(),
		`SELECT paid_at, review_deadline, status FROM payments WHERE id = ?`, SeedPaymentID,
	).Scan(&paidAt, &deadline, &status)
	if err != nil {
		t.Fatal(err)
	}

	tests := []struct {
		name, got, want string
	}{
		{"paid_at 26 horas atrás", paidAt, "2026-12-10T15:30:00Z"},
		{"prazo 72 horas depois do pagamento", deadline, "2026-12-13T15:30:00Z"},
		{"status retida", status, "held"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if tt.got != tt.want {
				t.Errorf("= %q, quero %q", tt.got, tt.want)
			}
		})
	}
}

func TestSeedCaseMessagesAreChronological(t *testing.T) {
	db := openMemory(t)
	if err := Seed(t.Context(), db, clock.Fixed{T: seedNow}); err != nil {
		t.Fatalf("Seed: %v", err)
	}

	for _, id := range []string{SeedCaseID, SeedOtherCaseID, SeedRoutineCaseID, SeedSpareCaseID} {
		t.Run(id, func(t *testing.T) {
			rows, err := db.QueryContext(t.Context(),
				`SELECT sent_at FROM case_messages WHERE case_id = ? ORDER BY seq`, id)
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = rows.Close() }()

			var prev string
			n := 0
			for rows.Next() {
				var sentAt string
				if err := rows.Scan(&sentAt); err != nil {
					t.Fatal(err)
				}
				if sentAt < prev {
					t.Errorf("mensagem %d enviada em %s, antes da anterior (%s)", n+1, sentAt, prev)
				}
				prev = sentAt
				n++
			}
			if err := rows.Err(); err != nil {
				t.Fatal(err)
			}
			if n == 0 {
				t.Fatal("caso sem mensagens")
			}
		})
	}
}

// Um seed que falha no meio não pode deixar o banco pela metade.
func TestSeedIsAllOrNothing(t *testing.T) {
	db := openMemory(t)
	// O segundo gerente já existe, então o Seed falha depois de gravar o primeiro.
	if _, err := db.ExecContext(t.Context(),
		`INSERT INTO managers (id, name, approval_limit_cents) VALUES (?, 'Já existe', 0)`, SeedOtherManagerID,
	); err != nil {
		t.Fatal(err)
	}

	if err := Seed(t.Context(), db, clock.Fixed{T: seedNow}); err == nil {
		t.Fatal("Seed com gerente duplicado foi aceito")
	}

	var n int
	if err := db.QueryRowContext(t.Context(),
		`SELECT COUNT(*) FROM managers WHERE id = ?`, SeedManagerID,
	).Scan(&n); err != nil {
		t.Fatal(err)
	}
	if n != 0 {
		t.Error("o Seed que falhou deixou o primeiro gerente gravado")
	}
}
