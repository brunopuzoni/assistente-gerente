// Command devdb prepara o banco de desenvolvimento: apaga, migra e semeia os
// casos fictícios da demo, e simula o antifraude liberando uma transação.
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
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/store"
)

const usage = `uso:
  devdb reset [-db ARQUIVO]
  devdb release [-db ARQUIVO] [PAYMENT_ID]   (padrão: pay_01)`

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
	case "release":
		return release(ctx, args[1:], stdout)
	default:
		return fmt.Errorf("comando desconhecido %q\n%s", args[0], usage)
	}
}

func reset(ctx context.Context, args []string, stdout io.Writer, clk clock.Clock) error {
	path, rest, err := parseDB("reset", args)
	if err != nil {
		return err
	}
	if len(rest) > 0 {
		return errors.New(usage)
	}

	// No modo WAL, o banco é o arquivo principal mais o -wal e o -shm. Sobrar
	// um deles ao lado de um arquivo novo corromperia o banco.
	for _, p := range []string{path, path + "-wal", path + "-shm"} {
		if err := removeIfExists(p); err != nil {
			return err
		}
	}

	db, err := store.Open(ctx, path)
	if err != nil {
		return err
	}
	defer func() { _ = db.Close() }()
	if err := store.Seed(ctx, db, clk); err != nil {
		return err
	}
	_, err = fmt.Fprintf(stdout, "banco recriado em %s, com os casos %s, %s e %s\n", path, store.SeedCaseID, store.SeedRoutineCaseID, store.SeedSpareCaseID)
	return err
}

// release faz o papel do antifraude na demo: libera a transação retida, para
// mostrar o cancelamento recusado com not_held.
func release(ctx context.Context, args []string, stdout io.Writer) error {
	path, rest, err := parseDB("release", args)
	if err != nil {
		return err
	}
	id := domain.PaymentID(store.SeedPaymentID)
	switch len(rest) {
	case 0:
	case 1:
		id = domain.PaymentID(rest[0])
	default:
		return errors.New(usage)
	}

	db, err := store.Open(ctx, path)
	if err != nil {
		return err
	}
	defer func() { _ = db.Close() }()
	if err := store.ReleaseHeldPayment(ctx, db, id); err != nil {
		return err
	}
	_, err = fmt.Fprintf(stdout, "transação %s liberada pelo antifraude\n", id)
	return err
}

// parseDB lê o -db (ou MCP_DB) e devolve os argumentos que sobraram.
func parseDB(cmd string, args []string) (string, []string, error) {
	fs := flag.NewFlagSet(cmd, flag.ContinueOnError)
	path := fs.String("db", os.Getenv("MCP_DB"), "arquivo do banco (variável MCP_DB)")
	if err := fs.Parse(args); err != nil {
		return "", nil, err
	}
	if *path == "" {
		return "", nil, errors.New("informe o banco com -db ou MCP_DB")
	}
	return *path, fs.Args(), nil
}

func removeIfExists(path string) error {
	if err := os.Remove(path); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return fmt.Errorf("apagar %s: %w", path, err)
	}
	return nil
}
