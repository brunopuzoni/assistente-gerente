// Package auth valida o JWT do gerente e expõe a identidade dele às tools.
package auth

import (
	"context"
	"crypto/ed25519"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"time"

	"github.com/golang-jwt/jwt/v5"
	mcpauth "github.com/modelcontextprotocol/go-sdk/auth"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/clock"
)

// Valores padrão do emissor de desenvolvimento (cmd/devtoken).
const (
	DefaultIssuer   = "devtoken"
	DefaultAudience = "assistente-gerente-mcp"
)

// MaxTTL é a maior validade aceita para um token.
const MaxTTL = time.Hour

// RoleGerente é o único papel aceito hoje.
const RoleGerente = "gerente"

// Claims são as claims do token do gerente.
type Claims struct {
	Role string `json:"role"`
	jwt.RegisteredClaims
}

// Config configura o Verifier.
type Config struct {
	PublicKey ed25519.PublicKey
	Issuer    string
	Audience  string
	// Clock é o relógio usado na validação. Nil usa o relógio real.
	Clock  clock.Clock
	Logger *slog.Logger
}

// ParsePublicKey lê uma chave pública Ed25519 em PEM (PKIX).
func ParsePublicKey(pemBytes []byte) (ed25519.PublicKey, error) {
	key, err := jwt.ParseEdPublicKeyFromPEM(pemBytes)
	if err != nil {
		return nil, fmt.Errorf("ler chave pública: %w", err)
	}
	pub, ok := key.(ed25519.PublicKey)
	if !ok {
		return nil, fmt.Errorf("chave pública não é Ed25519: %T", key)
	}
	return pub, nil
}

// Verifier valida tokens EdDSA emitidos para este servidor.
type Verifier struct {
	key    ed25519.PublicKey
	parser *jwt.Parser
	clock  clock.Clock
	logger *slog.Logger
}

// NewVerifier cria um Verifier. Issuer e Audience são obrigatórios.
func NewVerifier(cfg Config) (*Verifier, error) {
	if len(cfg.PublicKey) != ed25519.PublicKeySize {
		return nil, errors.New("chave pública Ed25519 inválida")
	}
	if cfg.Issuer == "" || cfg.Audience == "" {
		return nil, errors.New("issuer e audience são obrigatórios")
	}
	clk := cfg.Clock
	if clk == nil {
		clk = clock.System{}
	}
	logger := cfg.Logger
	if logger == nil {
		logger = slog.New(slog.DiscardHandler)
	}
	return &Verifier{
		key: cfg.PublicKey,
		parser: jwt.NewParser(
			// Fixar o algoritmo impede que o cabeçalho do token escolha outro
			// (alg=none, ou HS256 usando a chave pública como segredo).
			jwt.WithValidMethods([]string{jwt.SigningMethodEdDSA.Alg()}),
			jwt.WithIssuer(cfg.Issuer),
			jwt.WithAudience(cfg.Audience),
			jwt.WithExpirationRequired(),
			jwt.WithIssuedAt(),
			jwt.WithTimeFunc(clk.Now),
		),
		clock:  clk,
		logger: logger,
	}, nil
}

// Verify implementa mcpauth.TokenVerifier. Em caso de falha, devolve só
// mcpauth.ErrInvalidToken: o motivo vai para o log, não para o cliente.
func (v *Verifier) Verify(ctx context.Context, token string, _ *http.Request) (*mcpauth.TokenInfo, error) {
	c, err := v.parse(token)
	if err != nil {
		v.logger.InfoContext(ctx, "token rejeitado", "reason", err.Error())
		return nil, mcpauth.ErrInvalidToken
	}
	return &mcpauth.TokenInfo{
		UserID:     c.Subject,
		Expiration: c.ExpiresAt.Time,
		Extra:      map[string]any{"role": c.Role},
	}, nil
}

func (v *Verifier) parse(token string) (*Claims, error) {
	var c Claims
	if _, err := v.parser.ParseWithClaims(token, &c, func(*jwt.Token) (any, error) {
		return v.key, nil
	}); err != nil {
		return nil, err
	}
	if c.Subject == "" {
		return nil, errors.New("sub ausente")
	}
	if c.Role != RoleGerente {
		return nil, fmt.Errorf("role %q não aceito", c.Role)
	}
	// Um token de longa duração vazado vale por muito tempo. Medir a partir de
	// agora, e não do iat, também barra um iat forjado no passado.
	if c.ExpiresAt.Sub(v.clock.Now()) > MaxTTL {
		return nil, fmt.Errorf("validade acima de %s", MaxTTL)
	}
	return &c, nil
}
