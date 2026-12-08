package store

import (
	"bytes"
	"context"
	"database/sql"
	_ "embed"
	"encoding/json"
	"fmt"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
)

// guidanceCorpus é o manual do gerente fictício (ADR 0009). Fica num arquivo
// à parte para que o texto seja revisado sem ler código.
//
//go:embed guidance.json
var guidanceCorpus []byte

type guidanceEntry struct {
	ID       domain.PassageID `json:"id"`
	Audience domain.Audience  `json:"audience"`
	Title    string           `json:"title"`
	Text     string           `json:"text"`
}

// loadGuidance lê o corpus embutido. Um campo desconhecido é erro, para que
// um erro de digitação, como "audiance", não grave um trecho sem audiência.
func loadGuidance() ([]guidanceEntry, error) {
	dec := json.NewDecoder(bytes.NewReader(guidanceCorpus))
	dec.DisallowUnknownFields()
	var entries []guidanceEntry
	if err := dec.Decode(&entries); err != nil {
		return nil, fmt.Errorf("ler a base de conhecimento: %w", err)
	}
	return entries, nil
}

// seedGuidance grava o corpus na transação do seed. A audiência e o formato
// do id são conferidos pelo CHECK da tabela.
func seedGuidance(ctx context.Context, tx *sql.Tx) error {
	entries, err := loadGuidance()
	if err != nil {
		return err
	}
	for _, e := range entries {
		if _, err := tx.ExecContext(ctx,
			`INSERT INTO guidance_passages (id, audience, title, text) VALUES (?, ?, ?, ?)`,
			e.ID, e.Audience, e.Title, e.Text,
		); err != nil {
			return fmt.Errorf("gravar o trecho %s: %w", e.ID, err)
		}
	}
	return nil
}
