// Command mcp-server expõe as tools do assistente do gerente por Streamable HTTP.
package main

import (
	"context"
	"flag"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"
)

// version é definida no build, com -ldflags "-X main.version=...".
var version = "dev"

func main() {
	logger := slog.New(slog.NewJSONHandler(os.Stderr, nil))

	if err := run(logger); err != nil {
		logger.Error("servidor encerrado com erro", "err", err)
		os.Exit(1)
	}
}

func run(logger *slog.Logger) error {
	addr := flag.String("addr", envOr("MCP_ADDR", ":8080"), "endereço HTTP (variável MCP_ADDR)")
	flag.Parse()

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	srv := &http.Server{
		Addr:    *addr,
		Handler: newHandler(logger),
		// Evita que um cliente segure a conexão enviando os cabeçalhos aos poucos.
		ReadHeaderTimeout: 5 * time.Second,
	}

	// ListenAndServe bloqueia. Rodar à parte deixa o select esperar tanto uma
	// falha ao subir quanto o sinal de parada. O buffer impede que a goroutine
	// fique presa no envio quando ninguém mais lê o canal.
	errc := make(chan error, 1)
	go func() {
		logger.Info("servidor iniciado", "addr", *addr, "version", version)
		errc <- srv.ListenAndServe()
	}()

	select {
	case err := <-errc:
		return err
	case <-ctx.Done():
	}

	logger.Info("encerrando")
	shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	return srv.Shutdown(shutdownCtx)
}

func envOr(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}
