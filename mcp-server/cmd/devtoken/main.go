// Command devtoken faz o papel do provedor de identidade em desenvolvimento:
// gera o par de chaves Ed25519 e emite o token de um gerente.
//
// Só para desenvolvimento. Em produção o token vem de um IdP, e o servidor
// lê a chave pública de um JWKS.
package main

import (
	"crypto/ed25519"
	"crypto/rand"
	"crypto/x509"
	"encoding/pem"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"

	"github.com/golang-jwt/jwt/v5"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/auth"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/clock"
)

const usage = `uso:
  devtoken keygen [-out DIR]
  devtoken token  [-key ARQUIVO] -sub ID_DO_GERENTE [-role PAPEL] [-ttl DURAÇÃO]`

func main() {
	if err := run(os.Args[1:], os.Stdout, clock.System{}); err != nil {
		fmt.Fprintln(os.Stderr, "devtoken:", err)
		os.Exit(1)
	}
}

func run(args []string, stdout io.Writer, clk clock.Clock) error {
	if len(args) == 0 {
		return errors.New(usage)
	}
	switch args[0] {
	case "keygen":
		return keygen(args[1:], stdout)
	case "token":
		return token(args[1:], stdout, clk)
	default:
		return fmt.Errorf("comando desconhecido %q\n%s", args[0], usage)
	}
}

func keygen(args []string, stdout io.Writer) error {
	fs := flag.NewFlagSet("keygen", flag.ContinueOnError)
	out := fs.String("out", ".dev", "diretório das chaves")
	if err := fs.Parse(args); err != nil {
		return err
	}

	pub, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		return err
	}
	privDER, err := x509.MarshalPKCS8PrivateKey(priv)
	if err != nil {
		return err
	}
	pubDER, err := x509.MarshalPKIXPublicKey(pub)
	if err != nil {
		return err
	}

	if err := os.MkdirAll(*out, 0o700); err != nil {
		return err
	}
	privPath := filepath.Join(*out, "jwt.key")
	pubPath := filepath.Join(*out, "jwt.pub")
	if err := writePEM(privPath, "PRIVATE KEY", privDER, 0o600); err != nil {
		return err
	}
	if err := writePEM(pubPath, "PUBLIC KEY", pubDER, 0o644); err != nil {
		return err
	}
	_, err = fmt.Fprintf(stdout, "chave privada: %s\nchave pública: %s\n", privPath, pubPath)
	return err
}

// writePEM não sobrescreve: trocar a chave sem querer invalida todos os
// tokens já emitidos.
func writePEM(path, blockType string, der []byte, perm os.FileMode) error {
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, perm)
	if err != nil {
		return err
	}
	if err := pem.Encode(f, &pem.Block{Type: blockType, Bytes: der}); err != nil {
		return errors.Join(err, f.Close())
	}
	return f.Close()
}

func token(args []string, stdout io.Writer, clk clock.Clock) error {
	fs := flag.NewFlagSet("token", flag.ContinueOnError)
	keyPath := fs.String("key", ".dev/jwt.key", "chave privada em PEM")
	sub := fs.String("sub", "", "id do gerente (obrigatório)")
	role := fs.String("role", auth.RoleGerente, "papel")
	// O padrão é o teto do servidor: um token mais curto venceria no meio de
	// uma demo, com a tela ainda aberta.
	ttl := fs.Duration("ttl", auth.MaxTTL, "validade do token, até 1h")
	iss := fs.String("iss", auth.DefaultIssuer, "emissor")
	aud := fs.String("aud", auth.DefaultAudience, "audiência")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if *sub == "" {
		return errors.New("-sub é obrigatório")
	}

	pemBytes, err := os.ReadFile(*keyPath)
	if err != nil {
		return err
	}
	key, err := jwt.ParseEdPrivateKeyFromPEM(pemBytes)
	if err != nil {
		return fmt.Errorf("ler chave privada: %w", err)
	}

	t := clk.Now()
	claims := auth.Claims{
		Role:      *role,
		Issuer:    *iss,
		Subject:   *sub,
		Audience:  jwt.ClaimStrings{*aud},
		IssuedAt:  jwt.NewNumericDate(t),
		ExpiresAt: jwt.NewNumericDate(t.Add(*ttl)),
	}
	signed, err := jwt.NewWithClaims(jwt.SigningMethodEdDSA, claims).SignedString(key)
	if err != nil {
		return err
	}
	_, err = fmt.Fprintln(stdout, signed)
	return err
}
