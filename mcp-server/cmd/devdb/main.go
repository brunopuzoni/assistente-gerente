// Command devdb prepara o banco de desenvolvimento: apaga, migra e semeia o
// caso fictício da demo.
//
// Só para desenvolvimento.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"os"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/clock"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/store"
)

const usage = `uso:
  devdb reset [-db ARQUIVO]`

func main() {
	if err := run(context.Background(), os.Args[1:], os.Stdout, clock.System{}); err != nil {
		fmt.Fprintln(os.Stderr, "devdb:", err)
		os.Exit(1)
	}
}

func run(ctx context.Context, args []string, stdout io.Writer, clk clock.Clock) error {
	if len(args) == 0 {
		return errors.New(usage)
	}
	switch args[0] {
	case "reset":
		return reset(ctx, args[1:], stdout, clk)
	default:
		return fmt.Errorf("comando desconhecido %q\n%s", args[0], usage)
	}
}

func reset(ctx context.Context, args []string, stdout io.Writer, clk clock.Clock) error {
	fs := flag.NewFlagSet("reset", flag.ContinueOnError)
	path := fs.String("db", os.Getenv("MCP_DB"), "arquivo do banco (variável MCP_DB)")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if *path == "" {
		return errors.New("informe o banco com -db ou MCP_DB")
	}

	// No modo WAL, o banco é o arquivo principal mais o -wal e o -shm. Sobrar
	// um deles ao lado de um arquivo novo corromperia o banco.
	for _, p := range []string{*path, *path + "-wal", *path + "-shm"} {
		if err := removeIfExists(p); err != nil {
			return err
		}
	}

	db, err := store.Open(ctx, *path)
	if err != nil {
		return err
	}
	defer func() { _ = db.Close() }()
	if err := store.Seed(ctx, db, clk); err != nil {
		return err
	}
	_, err = fmt.Fprintf(stdout, "banco recriado em %s, com o caso %s\n", *path, store.SeedCaseID)
	return err
}

func removeIfExists(path string) error {
	if err := os.Remove(path); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return fmt.Errorf("apagar %s: %w", path, err)
	}
	return nil
}
