package auth

import (
	"crypto/ed25519"
	"crypto/rand"
	"errors"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	mcpauth "github.com/modelcontextprotocol/go-sdk/auth"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/clock"
)

var now = time.Date(2026, 12, 11, 14, 30, 0, 0, time.UTC)

func newKey(t *testing.T) (ed25519.PublicKey, ed25519.PrivateKey) {
	t.Helper()
	pub, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	return pub, priv
}

func validClaims() Claims {
	return Claims{
		Role:      RoleGerente,
		Issuer:    DefaultIssuer,
		Subject:   "G001",
		Audience:  jwt.ClaimStrings{DefaultAudience},
		IssuedAt:  jwt.NewNumericDate(now),
		ExpiresAt: jwt.NewNumericDate(now.Add(15 * time.Minute)),
	}
}

func sign(t *testing.T, key ed25519.PrivateKey, c Claims) string {
	t.Helper()
	s, err := jwt.NewWithClaims(jwt.SigningMethodEdDSA, c).SignedString(key)
	if err != nil {
		t.Fatal(err)
	}
	return s
}

func TestVerify(t *testing.T) {
	pub, priv := newKey(t)
	_, otherPriv := newKey(t)

	v, err := NewVerifier(Config{
		PublicKey: pub,
		Issuer:    DefaultIssuer,
		Audience:  DefaultAudience,
		Clock:     clock.Fixed{T: now},
	})
	if err != nil {
		t.Fatal(err)
	}

	with := func(change func(*Claims)) string {
		c := validClaims()
		change(&c)
		return sign(t, priv, c)
	}

	hs256 := func() string {
		// Ataque clássico: HS256 com a chave pública como segredo HMAC.
		s, err := jwt.NewWithClaims(jwt.SigningMethodHS256, validClaims()).SignedString([]byte(pub))
		if err != nil {
			t.Fatal(err)
		}
		return s
	}

	none := func() string {
		s, err := jwt.NewWithClaims(jwt.SigningMethodNone, validClaims()).SignedString(jwt.UnsafeAllowNoneSignatureType)
		if err != nil {
			t.Fatal(err)
		}
		return s
	}

	tests := []struct {
		name    string
		token   string
		wantErr bool
	}{
		{"válido", sign(t, priv, validClaims()), false},
		{"expirado", with(func(c *Claims) { c.ExpiresAt = jwt.NewNumericDate(now.Add(-time.Second)) }), true},
		{"sem exp", with(func(c *Claims) { c.ExpiresAt = nil }), true},
		{"validade longa demais", with(func(c *Claims) { c.ExpiresAt = jwt.NewNumericDate(now.Add(MaxTTL + time.Minute)) }), true},
		{"iat no futuro", with(func(c *Claims) { c.IssuedAt = jwt.NewNumericDate(now.Add(time.Minute)) }), true},
		{"aud de outro serviço", with(func(c *Claims) { c.Audience = jwt.ClaimStrings{"outro-servico"} }), true},
		{"sem aud", with(func(c *Claims) { c.Audience = nil }), true},
		{"iss errado", with(func(c *Claims) { c.Issuer = "outro-emissor" }), true},
		{"sem sub", with(func(c *Claims) { c.Subject = "" }), true},
		{"sem role", with(func(c *Claims) { c.Role = "" }), true},
		{"role desconhecido", with(func(c *Claims) { c.Role = "admin" }), true},
		{"assinado por outra chave", sign(t, otherPriv, validClaims()), true},
		{"algoritmo trocado para HS256", hs256(), true},
		{"algoritmo none", none(), true},
		{"lixo", "nao-e-um-jwt", true},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			info, err := v.Verify(t.Context(), tt.token, nil)
			if tt.wantErr {
				if !errors.Is(err, mcpauth.ErrInvalidToken) {
					t.Fatalf("erro = %v, quero ErrInvalidToken", err)
				}
				return
			}
			if err != nil {
				t.Fatalf("erro inesperado: %v", err)
			}
			if info.UserID != "G001" {
				t.Errorf("UserID = %q, quero G001", info.UserID)
			}
			if info.Extra["role"] != RoleGerente {
				t.Errorf("role = %v, quero %q", info.Extra["role"], RoleGerente)
			}
			if !info.Expiration.Equal(now.Add(15 * time.Minute)) {
				t.Errorf("Expiration = %v", info.Expiration)
			}
		})
	}
}

func TestNewVerifierRejectsBadConfig(t *testing.T) {
	pub, _ := newKey(t)
	tests := []struct {
		name string
		cfg  Config
	}{
		{"sem chave", Config{Issuer: "i", Audience: "a"}},
		{"sem issuer", Config{PublicKey: pub, Audience: "a"}},
		{"sem audience", Config{PublicKey: pub, Issuer: "i"}},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if _, err := NewVerifier(tt.cfg); err == nil {
				t.Fatal("quero erro")
			}
		})
	}
}
