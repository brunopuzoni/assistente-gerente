package telemetry

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"os"
	"strings"
	"testing"

	"go.opentelemetry.io/otel"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
)

func TestEnabled(t *testing.T) {
	cases := []struct {
		name string
		env  map[string]string
		want bool
	}{
		{"sem nada configurado", map[string]string{}, false},
		{"endpoint geral", map[string]string{"OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4318"}, true},
		{"só traces", map[string]string{"OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://localhost:4318/v1/traces"}, true},
		{"desligado vence o endpoint", map[string]string{"OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4318", "OTEL_SDK_DISABLED": "TRUE"}, false},
		{"endpoint em branco", map[string]string{"OTEL_EXPORTER_OTLP_ENDPOINT": "  "}, false},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if got := Enabled(func(k string) string { return tc.env[k] }); got != tc.want {
				t.Errorf("Enabled = %v, quer %v", got, tc.want)
			}
		})
	}
}

// Sem coletor, Setup não monta exportador nenhum: testes e CI não dependem de
// rede.
func TestSetupWithoutCollectorExportsNothing(t *testing.T) {
	p, err := Setup(t.Context(), func(string) string { return "" }, slog.New(slog.DiscardHandler), "teste", "0")
	if err != nil {
		t.Fatal(err)
	}
	if p.Tracers != nil || p.Meters != nil {
		t.Errorf("provedores montados sem coletor: %+v", p)
	}
	if err := p.Shutdown(t.Context()); err != nil {
		t.Errorf("Shutdown: %v", err)
	}
}

func TestLogHandlerAddsTraceIDs(t *testing.T) {
	var buf bytes.Buffer
	logger := slog.New(LogHandler{Handler: slog.NewJSONHandler(&buf, nil)}).With("tool", "get_payment")

	ctx, span := sdktrace.NewTracerProvider().Tracer("teste").Start(t.Context(), "op")
	logger.InfoContext(ctx, "com span")
	span.End()
	logger.InfoContext(t.Context(), "sem span")

	lines := bytes.Split(bytes.TrimSpace(buf.Bytes()), []byte("\n"))
	if len(lines) != 2 {
		t.Fatalf("linhas = %d, quer 2", len(lines))
	}
	var with, without map[string]any
	if err := json.Unmarshal(lines[0], &with); err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(lines[1], &without); err != nil {
		t.Fatal(err)
	}
	if with["trace_id"] != span.SpanContext().TraceID().String() || with["span_id"] != span.SpanContext().SpanID().String() {
		t.Errorf("ids do span ausentes ou errados: %v", with)
	}
	if with["tool"] != "get_payment" {
		t.Errorf("o With se perdeu: %v", with)
	}
	if _, ok := without["trace_id"]; ok {
		t.Errorf("trace_id numa linha sem span: %v", without)
	}
}

// Os erros internos do OpenTelemetry saem no log JSON do servidor, e não em
// texto puro no stderr. Um endpoint inválido não impede o servidor de subir.
func TestOTelErrorsGoToTheLog(t *testing.T) {
	// Os exportadores leem o endpoint do processo, e não do getenv.
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://[invalido")
	var buf bytes.Buffer
	logger := slog.New(slog.NewJSONHandler(&buf, nil))

	p, err := Setup(t.Context(), os.Getenv, logger, "teste", "0")
	if err != nil {
		t.Fatalf("um endpoint inválido derrubou o Setup: %v", err)
	}
	// Contexto já cancelado: nada tenta sair pela rede.
	done, cancel := context.WithCancel(t.Context())
	cancel()
	_ = p.Shutdown(done)
	otel.Handle(errors.New("coletor fora do ar"))

	var msgs []string
	for line := range strings.SplitSeq(strings.TrimSpace(buf.String()), "\n") {
		var rec map[string]any
		if err := json.Unmarshal([]byte(line), &rec); err != nil {
			t.Fatalf("linha fora do JSON: %q", line)
		}
		msgs = append(msgs, rec["level"].(string)+" "+rec["msg"].(string))
	}
	for _, want := range []string{"ERROR parse url", "WARN falha na telemetria"} {
		if !strings.Contains(strings.Join(msgs, "|"), want) {
			t.Errorf("sem %q no log: %v", want, msgs)
		}
	}
}
