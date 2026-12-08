package tools

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"strconv"
	"time"

	"github.com/modelcontextprotocol/go-sdk/jsonrpc"
	"github.com/modelcontextprotocol/go-sdk/mcp"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/metric"
	metricnoop "go.opentelemetry.io/otel/metric/noop"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/trace"
	tracenoop "go.opentelemetry.io/otel/trace/noop"
)

// Observability diz para onde vão os spans e as métricas das chamadas MCP. O
// valor zero não exporta nada, o que é o caso dos testes e de quem roda sem
// coletor (ADR 0010).
type Observability struct {
	Tracers    trace.TracerProvider
	Meters     metric.MeterProvider
	Propagator propagation.TextMapPropagator
}

const instrumentationName = "github.com/brunopuzoni/assistente-gerente/mcp-server/internal/tools"

// Nomes das convenções semânticas de GenAI para MCP, versão v0.1.0 (ADR 0010).
// Estão em status Development: uma versão nova da convenção pede revisar
// estes nomes e o dashboard juntos.
const (
	attrMethod          = "mcp.method.name"
	attrProtocolVersion = "mcp.protocol.version"
	attrToolName        = "gen_ai.tool.name"
	attrOperation       = "gen_ai.operation.name"
	attrErrorType       = "error.type"
	attrRPCStatus       = "rpc.status_code"
	attrRequestID       = "jsonrpc.request.id"
	attrNetProtocol     = "network.protocol.name"
	attrNetTransport    = "network.transport"
	attrUserID          = "user.id"

	// Os nossos: o desfecho separa "a tool falhou" de "o banco recusou".
	attrOutcome = "assistente.tool.outcome"
	attrRefusal = "assistente.tool.refusal"

	errorTypeOther = "_OTHER"
	// O nome de uma tool que não existe vem do cliente (ou do LLM, no passo
	// com autonomia). Na métrica e no nome do span, ele abriria uma série por
	// nome inventado; vira este valor, e o nome recebido fica só no log.
	unknownTool = "_OTHER"
)

// Os buckets da convenção começam em 10 ms. Os sistemas simulados respondem
// em milissegundos, e sem os três primeiros toda chamada cairia no mesmo
// bucket (ADR 0010).
var durationBuckets = []float64{0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 30, 60, 120, 300}

// Desfechos de uma chamada de tool, com valores fixos para a métrica não
// ganhar uma série por mensagem de erro.
const (
	outcomeOK            = "ok"
	outcomeRefused       = "refused"
	outcomeNotFound      = "not_found"
	outcomeInvalidInput  = "invalid_input"
	outcomeKeyReused     = "key_reused"
	outcomeNoIdentity    = "no_identity"
	outcomeInternal      = "internal"
	outcomeProtocolError = "protocol_error"
)

// callOutcome é preenchido pelos handlers durante a chamada e lido pelo
// middleware no fim. Só os handlers sabem se um erro foi "não encontrado" ou
// se um resultado é uma recusa de negócio.
type callOutcome struct {
	outcome string
	refusal string
}

type outcomeKey struct{}

func setOutcome(ctx context.Context, outcome string) {
	if o, ok := ctx.Value(outcomeKey{}).(*callOutcome); ok {
		o.outcome = outcome
	}
}

// setRefusal marca uma recusa de negócio: a tool respondeu certo, e o banco
// recusou a ação. Não é erro.
func setRefusal(ctx context.Context, reason string) {
	if o, ok := ctx.Value(outcomeKey{}).(*callOutcome); ok {
		o.outcome, o.refusal = outcomeRefused, reason
	}
}

// observeCalls mede todo método MCP (métrica e span) e grava a linha de log
// de cada chamada de tool. Fica num middleware, e não em cada handler, para
// que nenhuma tool nova fique sem log nem métrica. known são as tools
// registradas, só lidas depois de o servidor subir.
func observeCalls(logger *slog.Logger, version string, obs Observability, known map[string]bool) (mcp.Middleware, error) {
	if obs.Tracers == nil {
		obs.Tracers = tracenoop.NewTracerProvider()
	}
	if obs.Meters == nil {
		obs.Meters = metricnoop.NewMeterProvider()
	}
	if obs.Propagator == nil {
		obs.Propagator = propagation.TraceContext{}
	}
	tracer := obs.Tracers.Tracer(instrumentationName, trace.WithInstrumentationVersion(version))
	duration, err := obs.Meters.Meter(instrumentationName, metric.WithInstrumentationVersion(version)).Float64Histogram(
		"mcp.server.operation.duration",
		metric.WithUnit("s"),
		metric.WithDescription("MCP request or notification duration as observed on the receiver from the time it was received until the result or ack is sent."),
		metric.WithExplicitBucketBoundaries(durationBuckets...),
	)
	if err != nil {
		return nil, fmt.Errorf("histograma de duração: %w", err)
	}

	return func(next mcp.MethodHandler) mcp.MethodHandler {
		return func(ctx context.Context, method string, req mcp.Request) (mcp.Result, error) {
			start := time.Now()
			call, isTool := req.(*mcp.CallToolRequest)
			tool, toolAttr := "", ""
			if isTool {
				if call.Params != nil {
					tool = call.Params.Name
				}
				toolAttr = unknownTool
				if known[tool] {
					toolAttr = tool
				}
			}

			// O pai do span vem do _meta da mensagem MCP, como a convenção
			// pede, e não do cabeçalho HTTP: um request HTTP pode levar várias
			// mensagens, e uma retentativa repete o HTTP.
			ctx = obs.Propagator.Extract(ctx, metaCarrier(paramsMeta(req)))
			name := method
			if isTool {
				name += " " + toolAttr
			}
			ctx, span := tracer.Start(ctx, name, trace.WithSpanKind(trace.SpanKindServer))
			outcome := &callOutcome{}
			ctx = context.WithValue(ctx, outcomeKey{}, outcome)

			res, err := next(ctx, method, req)

			attrs := []attribute.KeyValue{attribute.String(attrMethod, method)}
			if v := protocolVersion(req); v != "" {
				attrs = append(attrs, attribute.String(attrProtocolVersion, v))
			}
			if isTool {
				attrs = append(attrs, attribute.String(attrToolName, toolAttr), attribute.String(attrOperation, "execute_tool"))
			}

			errType, rpcStatus, statusMsg := classify(res, err, outcome, isTool)
			if errType != "" {
				attrs = append(attrs, attribute.String(attrErrorType, errType))
			}
			if rpcStatus != "" {
				attrs = append(attrs, attribute.String(attrRPCStatus, rpcStatus))
			}
			if isTool {
				attrs = append(attrs, attribute.String(attrOutcome, outcome.outcome))
				if outcome.refusal != "" {
					attrs = append(attrs, attribute.String(attrRefusal, outcome.refusal))
				}
			}

			elapsed := time.Since(start)
			duration.Record(ctx, elapsed.Seconds(), metric.WithAttributes(attrs...))

			// O gerente e o id da mensagem ficam só no span: na métrica, cada
			// um criaria uma série nova.
			sub := subject(req)
			span.SetAttributes(attrs...)
			span.SetAttributes(attribute.String(attrNetProtocol, "http"), attribute.String(attrNetTransport, "tcp"))
			if sub != "" {
				span.SetAttributes(attribute.String(attrUserID, sub))
			}
			if id := req.GetID(); id.IsValid() {
				span.SetAttributes(attribute.String(attrRequestID, fmt.Sprint(id.Raw())))
			}
			if errType != "" {
				span.SetStatus(codes.Error, statusMsg)
			}
			span.End()

			if isTool {
				logger.InfoContext(ctx, "tool chamada",
					"tool", tool,
					"sub", sub,
					"duration_ms", elapsed.Milliseconds(),
					"outcome", outcome.outcome,
					"version", version,
				)
			}
			return res, err
		}
	}, nil
}

// classify devolve o error.type e o rpc.status_code da convenção, a descrição
// do status do span e, para tools, completa o desfecho.
//
// A descrição nunca traz o texto do erro da tool: a mensagem de validação do
// schema pode repetir o valor recebido.
func classify(res mcp.Result, err error, outcome *callOutcome, isTool bool) (errType, rpcStatus, statusMsg string) {
	if err != nil {
		if isTool {
			outcome.outcome = outcomeProtocolError
		}
		var wire *jsonrpc.Error
		if errors.As(err, &wire) {
			code := strconv.FormatInt(wire.Code, 10)
			return code, code, wire.Message
		}
		return errorTypeOther, "", "erro de protocolo"
	}
	if r, ok := res.(*mcp.CallToolResult); ok && r.IsError {
		// A validação do schema roda antes do handler: um erro que nenhum
		// handler marcou é entrada fora do schema.
		if outcome.outcome == "" {
			outcome.outcome = outcomeInvalidInput
		}
		return errorTypeOther, "", "tool error: " + outcome.outcome
	}
	if outcome.outcome == "" {
		outcome.outcome = outcomeOK
	}
	return "", "", ""
}

func paramsMeta(req mcp.Request) map[string]any {
	params := req.GetParams()
	if params == nil {
		return nil
	}
	return params.GetMeta()
}

func protocolVersion(req mcp.Request) string {
	if extra := req.GetExtra(); extra != nil && extra.Header != nil {
		return extra.Header.Get("Mcp-Protocol-Version")
	}
	return ""
}

func subject(req mcp.Request) string {
	if extra := req.GetExtra(); extra != nil && extra.TokenInfo != nil {
		return extra.TokenInfo.UserID
	}
	return ""
}

// metaCarrier lê o traceparent e o tracestate do _meta. As chaves vêm sem
// prefixo, como a convenção define para o contexto de trace.
type metaCarrier map[string]any

func (m metaCarrier) Get(key string) string {
	s, _ := m[key].(string)
	return s
}

func (m metaCarrier) Set(string, string) {}

func (m metaCarrier) Keys() []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	return keys
}
