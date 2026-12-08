// Command mcp-server expõe as tools do assistente do gerente por Streamable HTTP.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/auth"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/clock"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/store"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/telemetry"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/tools"
)

// version é definida no build, com -ldflags "-X main.version=...".
var version = "dev"

func main() {
	logger := slog.New(telemetry.LogHandler{Handler: slog.NewJSONHandler(os.Stderr, nil)})

	if err := run(logger); err != nil {
		logger.Error("servidor encerrado com erro", "err", err)
		os.Exit(1)
	}
}

func run(logger *slog.Logger) error {
	addr := flag.String("addr", envOr("MCP_ADDR", ":8080"), "endereço HTTP (variável MCP_ADDR)")
	pubKeyPath := flag.String("jwt-public-key", os.Getenv("MCP_JWT_PUBLIC_KEY"), "chave pública Ed25519 em PEM (variável MCP_JWT_PUBLIC_KEY)")
	issuer := flag.String("jwt-issuer", envOr("MCP_JWT_ISSUER", auth.DefaultIssuer), "iss aceito (variável MCP_JWT_ISSUER)")
	audience := flag.String("jwt-audience", envOr("MCP_JWT_AUDIENCE", auth.DefaultAudience), "aud aceita (variável MCP_JWT_AUDIENCE)")
	dbPath := flag.String("db", os.Getenv("MCP_DB"), "arquivo do banco SQLite (variável MCP_DB)")
	minScore, err := envFloat("MCP_GUIDANCE_MIN_SCORE", store.DefaultGuidanceMinScore)
	if err != nil {
		return err
	}
	flag.Float64Var(&minScore, "guidance-min-score", minScore, "score mínimo de um trecho em search_guidance (variável MCP_GUIDANCE_MIN_SCORE)")
	flag.Parse()

	// Sem chave o servidor não sobe: não existe modo sem autenticação.
	if *pubKeyPath == "" {
		return errors.New("informe a chave pública com -jwt-public-key ou MCP_JWT_PUBLIC_KEY")
	}
	pemBytes, err := os.ReadFile(*pubKeyPath)
	if err != nil {
		return fmt.Errorf("ler chave pública (em desenvolvimento, gere com make dev-keys): %w", err)
	}
	pub, err := auth.ParsePublicKey(pemBytes)
	if err != nil {
		return err
	}
	verifier, err := auth.NewVerifier(auth.Config{
		PublicKey: pub,
		Issuer:    *issuer,
		Audience:  *audience,
		Logger:    logger,
	})
	if err != nil {
		return err
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	if *dbPath == "" {
		return errors.New("informe o banco com -db ou MCP_DB (em desenvolvimento, crie com make db-reset)")
	}
	db, err := store.Open(ctx, *dbPath)
	if err != nil {
		return err
	}
	defer func() { _ = db.Close() }()

	tel, err := telemetry.Setup(ctx, os.Getenv, logger, tools.ServerName, version)
	if err != nil {
		return err
	}
	defer func() {
		// O ctx já foi cancelado pelo sinal: o envio do que ficou no buffer
		// precisa de um prazo próprio.
		flushCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if err := tel.Shutdown(flushCtx); err != nil {
			logger.Warn("telemetria não enviada por completo", "err", err)
		}
	}()

	mcpServer, err := tools.NewServer(logger, store.New(db, clock.System{}),
		store.NewLexicalRetriever(db, minScore), version,
		tools.Observability{Tracers: tel.Tracers, Meters: tel.Meters})
	if err != nil {
		return err
	}

	srv := &http.Server{
		Addr:    *addr,
		Handler: newHandler(logger, verifier.Verify, mcpServer),
		// Evita que um cliente segure a conexão enviando os cabeçalhos aos poucos.
		ReadHeaderTimeout: 5 * time.Second,
	}

	// ListenAndServe bloqueia. Rodar à parte deixa o select esperar tanto uma
	// falha ao subir quanto o sinal de parada. O buffer impede que a goroutine
	// fique presa no envio quando ninguém mais lê o canal.
	errc := make(chan error, 1)
	go func() {
		logger.Info("servidor iniciado", "addr", *addr, "version", version, "telemetry", telemetry.Enabled(os.Getenv))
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

func envFloat(key string, fallback float64) (float64, error) {
	v := os.Getenv(key)
	if v == "" {
		return fallback, nil
	}
	f, err := strconv.ParseFloat(v, 64)
	if err != nil {
		return 0, fmt.Errorf("%s inválida: %w", key, err)
	}
	return f, nil
}

func envOr(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}
