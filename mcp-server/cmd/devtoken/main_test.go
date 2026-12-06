package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/auth"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/clock"
)

// O token emitido precisa passar pelo mesmo verificador do servidor.
func TestKeygenAndToken(t *testing.T) {
	dir := t.TempDir()
	clk := clock.Fixed{T: time.Date(2026, 12, 11, 14, 30, 0, 0, time.UTC)}

	if err := run([]string{"keygen", "-out", dir}, &bytes.Buffer{}, clk); err != nil {
		t.Fatalf("keygen: %v", err)
	}

	info, err := os.Stat(filepath.Join(dir, "jwt.key"))
	if err != nil {
		t.Fatal(err)
	}
	if perm := info.Mode().Perm(); perm != 0o600 {
		t.Errorf("permissão da chave privada = %o, quero 600", perm)
	}

	var out bytes.Buffer
	if err := run([]string{"token", "-key", filepath.Join(dir, "jwt.key"), "-sub", "G001"}, &out, clk); err != nil {
		t.Fatalf("token: %v", err)
	}

	pemBytes, err := os.ReadFile(filepath.Join(dir, "jwt.pub"))
	if err != nil {
		t.Fatal(err)
	}
	pub, err := auth.ParsePublicKey(pemBytes)
	if err != nil {
		t.Fatal(err)
	}
	v, err := auth.NewVerifier(auth.Config{
		PublicKey: pub,
		Issuer:    auth.DefaultIssuer,
		Audience:  auth.DefaultAudience,
		Clock:     clk,
	})
	if err != nil {
		t.Fatal(err)
	}
	ti, err := v.Verify(t.Context(), strings.TrimSpace(out.String()), nil)
	if err != nil {
		t.Fatalf("verificar token emitido: %v", err)
	}
	if ti.UserID != "G001" {
		t.Errorf("UserID = %q, quero G001", ti.UserID)
	}
}

func TestKeygenDoesNotOverwrite(t *testing.T) {
	dir := t.TempDir()
	args := []string{"keygen", "-out", dir}
	if err := run(args, &bytes.Buffer{}, clock.System{}); err != nil {
		t.Fatal(err)
	}
	if err := run(args, &bytes.Buffer{}, clock.System{}); err == nil {
		t.Fatal("segundo keygen sobrescreveu as chaves")
	}
}

func TestTokenRequiresSub(t *testing.T) {
	if err := run([]string{"token"}, &bytes.Buffer{}, clock.System{}); err == nil {
		t.Fatal("quero erro sem -sub")
	}
}
