package tools

import (
	"maps"
	"slices"
	"strings"
	"testing"

	"github.com/modelcontextprotocol/go-sdk/mcp"
	"go.opentelemetry.io/otel/attribute"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/store"
)

// observed é um ambiente com spans e métricas guardados em memória.
type observed struct {
	*env
	spans   *tracetest.SpanRecorder
	metrics *sdkmetric.ManualReader
}

func newObserved(t *testing.T) *observed {
	t.Helper()
	spans := tracetest.NewSpanRecorder()
	metrics := sdkmetric.NewManualReader()
	e := newEnvWith(t, Observability{
		Tracers: sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(spans)),
		Meters:  sdkmetric.NewMeterProvider(sdkmetric.WithReader(metrics)),
	})
	return &observed{env: e, spans: spans, metrics: metrics}
}

// toolPoints devolve os pontos do histograma de duração das chamadas de tool,
// cada um como mapa de atributos, com a contagem.
func (o *observed) toolPoints(t *testing.T) []map[string]string {
	t.Helper()
	var rm metricdata.ResourceMetrics
	if err := o.metrics.Collect(t.Context(), &rm); err != nil {
		t.Fatal(err)
	}
	var points []map[string]string
	for _, sm := range rm.ScopeMetrics {
		for _, m := range sm.Metrics {
			if m.Name != "mcp.server.operation.duration" {
				continue
			}
			if m.Unit != "s" {
				t.Errorf("unidade = %q, quer s", m.Unit)
			}
			hist, ok := m.Data.(metricdata.Histogram[float64])
			if !ok {
				t.Fatalf("a duração não é um histograma: %T", m.Data)
			}
			for _, dp := range hist.DataPoints {
				attrs := attrMap(dp.Attributes.ToSlice())
				if attrs[attrMethod] == "tools/call" {
					points = append(points, attrs)
				}
			}
		}
	}
	return points
}

// toolSpan devolve o último span da tool, o da chamada mais recente.
func (o *observed) toolSpan(t *testing.T, tool string) sdktrace.ReadOnlySpan {
	t.Helper()
	ended := o.spans.Ended()
	for _, s := range slices.Backward(ended) {
		if s.Name() == "tools/call "+tool {
			return s
		}
	}
	t.Fatalf("nenhum span tools/call %s", tool)
	return nil
}

func attrMap(kvs []attribute.KeyValue) map[string]string {
	m := map[string]string{}
	for _, kv := range kvs {
		m[string(kv.Key)] = kv.Value.String()
	}
	return m
}

func TestToolCallsAreMeasuredWithTheMCPConvention(t *testing.T) {
	cases := []struct {
		name    string
		call    func(t *testing.T, o *observed)
		tool    string
		outcome string
		errType string
		refusal string
	}{
		{
			name: "leitura ok",
			call: func(t *testing.T, o *observed) {
				o.call(t, store.SeedManagerID, "get_payment", map[string]any{"payment_id": store.SeedPaymentID})
			},
			tool: "get_payment", outcome: outcomeOK,
		},
		{
			name: "busca sem resposta na base é resultado, não erro",
			call: func(t *testing.T, o *observed) {
				o.call(t, store.SeedManagerID, "search_guidance", map[string]any{"query": "Qual a cotação do dólar hoje?"})
			},
			tool: "search_guidance", outcome: outcomeOK,
		},
		{
			name: "outra carteira é não encontrado, e conta como erro",
			call: func(t *testing.T, o *observed) {
				o.call(t, store.SeedOtherManagerID, "get_payment", map[string]any{"payment_id": store.SeedPaymentID})
			},
			tool: "get_payment", outcome: outcomeNotFound, errType: errorTypeOther,
		},
		{
			name: "entrada fora do schema",
			call: func(t *testing.T, o *observed) {
				o.call(t, store.SeedManagerID, "get_payment", map[string]any{"payment_id": "x"})
			},
			tool: "get_payment", outcome: outcomeInvalidInput, errType: errorTypeOther,
		},
		{
			name: "recusa do banco é resultado, não erro",
			call: func(t *testing.T, o *observed) {
				releaseSeedPayment(t, o.env)
				o.call(t, store.SeedManagerID, "cancel_held_payment", cancelArgs(store.SeedCaseID, store.SeedPaymentID, 1))
			},
			tool: "cancel_held_payment", outcome: outcomeRefused, refusal: "not_held",
		},
		{
			name: "chave reusada com outra entrada",
			call: func(t *testing.T, o *observed) {
				o.call(t, store.SeedManagerID, "record_case", recordArgs(store.SeedCaseID, 1))
				o.call(t, store.SeedManagerID, "record_case", map[string]any{
					"case_id": store.SeedCaseID, "outcome": "no_decision", "notes": "outra", "idempotency_key": newKey(1),
				})
			},
			tool: "record_case", outcome: outcomeKeyReused, errType: errorTypeOther,
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			o := newObserved(t)
			tc.call(t, o)

			points := o.toolPoints(t)
			last := points[len(points)-1]
			if len(points) > 1 {
				// O caso da chave reusada faz duas chamadas: a última é a que importa.
				last = findPoint(t, points, tc.outcome)
			}
			want := map[string]string{
				attrMethod:    "tools/call",
				attrToolName:  tc.tool,
				attrOperation: "execute_tool",
				attrOutcome:   tc.outcome,
			}
			if tc.errType != "" {
				want[attrErrorType] = tc.errType
			}
			if tc.refusal != "" {
				want[attrRefusal] = tc.refusal
			}
			delete(last, attrProtocolVersion)
			if !maps.Equal(last, want) {
				t.Errorf("atributos da métrica\n got %v\nwant %v", last, want)
			}

			span := o.toolSpan(t, tc.tool)
			if span.SpanKind() != trace.SpanKindServer {
				t.Errorf("tipo do span = %v, quer SERVER", span.SpanKind())
			}
			spanAttrs := attrMap(span.Attributes())
			if got := spanAttrs[attrUserID]; got == "" {
				t.Error("o span não tem o gerente (user.id)")
			}
			if (span.Status().Code.String() == "Error") != (tc.errType != "") {
				t.Errorf("status do span = %v com error.type %q", span.Status().Code, tc.errType)
			}
		})
	}
}

func findPoint(t *testing.T, points []map[string]string, outcome string) map[string]string {
	t.Helper()
	for _, p := range points {
		if p[attrOutcome] == outcome {
			return p
		}
	}
	t.Fatalf("nenhum ponto com o desfecho %s em %v", outcome, points)
	return nil
}

// A métrica não pode ganhar uma série por atendimento, nem levar o gerente ou
// um id de negócio para fora (ADR 0010).
func TestMetricAttributesAreLowCardinality(t *testing.T) {
	o := newObserved(t)
	o.call(t, store.SeedManagerID, "get_handoff", map[string]any{"case_id": store.SeedCaseID})
	o.call(t, store.SeedManagerID, "cancel_held_payment", cancelArgs(store.SeedCaseID, store.SeedPaymentID, 1))
	o.call(t, store.SeedOtherManagerID, "get_customer", map[string]any{"customer_id": "cus_01"})

	allowed := []string{attrMethod, attrProtocolVersion, attrToolName, attrOperation, attrErrorType, attrRPCStatus, attrOutcome, attrRefusal}
	for _, p := range o.toolPoints(t) {
		for key, value := range p {
			if !slices.Contains(allowed, key) {
				t.Errorf("atributo fora da lista na métrica: %s=%s", key, value)
			}
			for _, id := range []string{store.SeedManagerID, store.SeedOtherManagerID, store.SeedCaseID, store.SeedPaymentID, "cus_01"} {
				if value == id {
					t.Errorf("id de negócio na métrica: %s=%s", key, value)
				}
			}
		}
	}
}

// Um nome de tool inventado (pelo cliente ou pelo LLM) não vira série na
// métrica nem nome de span: cada nome abriria uma série nova.
func TestUnknownToolIsNotALabel(t *testing.T) {
	o := newObserved(t)
	for _, name := range []string{"inventada_1", "inventada_2"} {
		_, err := o.sessions[store.SeedManagerID].CallTool(t.Context(), &mcp.CallToolParams{Name: name, Arguments: map[string]any{}})
		if err == nil {
			t.Fatalf("%s: o SDK aceitou uma tool inexistente", name)
		}
	}

	points := o.toolPoints(t)
	if len(points) != 1 {
		t.Fatalf("séries = %d, quer 1 para as duas tools inventadas: %v", len(points), points)
	}
	p := points[0]
	if p[attrToolName] != unknownTool || p[attrOutcome] != outcomeProtocolError || p[attrErrorType] != "-32602" {
		t.Errorf("atributos da tool inventada: %v", p)
	}
	span := o.toolSpan(t, unknownTool)
	for _, kv := range span.Attributes() {
		if strings.HasPrefix(kv.Value.String(), "inventada") {
			t.Errorf("nome inventado no span: %s=%s", kv.Key, kv.Value.String())
		}
	}
}

// O pai do span vem do traceparent em params._meta, como a convenção pede: é
// o que liga o trace do agente ao do servidor.
func TestSpanParentComesFromMeta(t *testing.T) {
	o := newObserved(t)
	const traceID = "4bf92f3577b34da6a3ce929d0e0e4736"
	_, err := o.sessions[store.SeedManagerID].CallTool(t.Context(), &mcp.CallToolParams{
		Meta:      mcp.Meta{"traceparent": "00-" + traceID + "-00f067aa0ba902b7-01"},
		Name:      "get_handoff",
		Arguments: map[string]any{"case_id": store.SeedCaseID},
	})
	if err != nil {
		t.Fatal(err)
	}

	span := o.toolSpan(t, "get_handoff")
	if got := span.SpanContext().TraceID().String(); got != traceID {
		t.Errorf("trace id = %s, quer o do _meta %s", got, traceID)
	}
	if got := span.Parent().SpanID().String(); got != "00f067aa0ba902b7" {
		t.Errorf("pai = %s, quer o span do _meta", got)
	}
}

// Argumentos e resultados nunca vão para o span (ADR 0010).
func TestSpansCarryNoToolContent(t *testing.T) {
	o := newObserved(t)
	o.call(t, store.SeedManagerID, "record_case", recordArgs(store.SeedCaseID, 1))

	for _, kv := range o.toolSpan(t, "record_case").Attributes() {
		switch kv.Key {
		case "gen_ai.tool.call.arguments", "gen_ai.tool.call.result":
			t.Errorf("conteúdo da tool no span: %s", kv.Key)
		}
		if v := kv.Value.String(); v == "Cliente pediu o cancelamento." || v == store.SeedCaseID {
			t.Errorf("dado do atendimento no span: %s=%s", kv.Key, v)
		}
	}
}
