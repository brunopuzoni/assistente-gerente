// Package telemetry liga a exportação de traces e métricas por OTLP e põe o
// trace_id nas linhas de log (ADR 0010).
//
// A exportação só liga com um coletor configurado pelas variáveis padrão do
// OpenTelemetry (OTEL_EXPORTER_OTLP_ENDPOINT e afins). Sem elas, o servidor
// roda com os provedores no-op e nada sai do processo.
package telemetry

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"strings"
	"time"

	"github.com/go-logr/logr"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/exporters/otlp/otlpmetric/otlpmetrichttp"
	"go.opentelemetry.io/otel/exporters/otlp/otlptrace/otlptracehttp"
	"go.opentelemetry.io/otel/metric"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/resource"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
)

// Na demo, um painel que só muda a cada minuto (o padrão do SDK) parece
// parado. OTEL_METRIC_EXPORT_INTERVAL continua mandando quando definida.
const defaultMetricInterval = 10 * time.Second

// Providers são os provedores de trace e de métrica, e o que fazer ao encerrar.
type Providers struct {
	Tracers trace.TracerProvider
	Meters  metric.MeterProvider
	// Shutdown envia o que ficou no buffer. Sem exportação, não faz nada.
	Shutdown func(context.Context) error
}

// Enabled diz se há um coletor configurado nas variáveis do OpenTelemetry.
func Enabled(getenv func(string) string) bool {
	if strings.EqualFold(strings.TrimSpace(getenv("OTEL_SDK_DISABLED")), "true") {
		return false
	}
	for _, key := range []string{"OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"} {
		if strings.TrimSpace(getenv(key)) != "" {
			return true
		}
	}
	return false
}

// Setup monta os provedores. Sem coletor configurado, devolve nil nos
// provedores, e quem usa cai no no-op.
//
// getenv só decide se a exportação liga. O destino e o resto da configuração
// os exportadores leem direto das variáveis OTEL_* do processo, e o envio é
// sempre por HTTP: OTEL_EXPORTER_OTLP_PROTOCOL não é lida.
func Setup(ctx context.Context, getenv func(string) string, logger *slog.Logger, service, version string) (Providers, error) {
	noop := Providers{Shutdown: func(context.Context) error { return nil }}
	if !Enabled(getenv) {
		return noop, nil
	}

	// Sem isto, um coletor fora do ar ou um endpoint inválido aparecem no
	// stderr em texto puro, no meio das linhas JSON do log. O servidor segue
	// no ar nos dois casos: a telemetria não derruba o atendimento.
	otel.SetLogger(logr.FromSlogHandler(logger.Handler()))
	otel.SetErrorHandler(otel.ErrorHandlerFunc(func(err error) {
		logger.Warn("falha na telemetria", "err", err)
	}))

	res, err := resource.Merge(resource.Default(), resource.NewSchemaless(
		attribute.String("service.name", service),
		attribute.String("service.version", version),
	))
	if err != nil {
		return noop, fmt.Errorf("resource da telemetria: %w", err)
	}

	spanExporter, err := otlptracehttp.New(ctx)
	if err != nil {
		return noop, fmt.Errorf("exportador de traces: %w", err)
	}
	metricExporter, err := otlpmetrichttp.New(ctx)
	if err != nil {
		return noop, fmt.Errorf("exportador de métricas: %w", err)
	}

	var readerOpts []sdkmetric.PeriodicReaderOption
	if strings.TrimSpace(getenv("OTEL_METRIC_EXPORT_INTERVAL")) == "" {
		readerOpts = append(readerOpts, sdkmetric.WithInterval(defaultMetricInterval))
	}
	tracers := sdktrace.NewTracerProvider(sdktrace.WithBatcher(spanExporter), sdktrace.WithResource(res))
	meters := sdkmetric.NewMeterProvider(
		sdkmetric.WithReader(sdkmetric.NewPeriodicReader(metricExporter, readerOpts...)),
		sdkmetric.WithResource(res),
	)
	return Providers{
		Tracers: tracers,
		Meters:  meters,
		Shutdown: func(ctx context.Context) error {
			return errors.Join(tracers.Shutdown(ctx), meters.Shutdown(ctx))
		},
	}, nil
}

// LogHandler acrescenta trace_id e span_id às linhas de log que têm um span
// no contexto, para ir de um log ao trace dele.
type LogHandler struct {
	slog.Handler
}

// Handle grava o registro com os ids do span, quando há um.
func (h LogHandler) Handle(ctx context.Context, r slog.Record) error {
	if sc := trace.SpanContextFromContext(ctx); sc.IsValid() {
		r.AddAttrs(slog.String("trace_id", sc.TraceID().String()), slog.String("span_id", sc.SpanID().String()))
	}
	return h.Handler.Handle(ctx, r)
}

// WithAttrs mantém o LogHandler por fora, para os ids continuarem saindo.
func (h LogHandler) WithAttrs(attrs []slog.Attr) slog.Handler {
	return LogHandler{h.Handler.WithAttrs(attrs)}
}

// WithGroup mantém o LogHandler por fora, para os ids continuarem saindo.
func (h LogHandler) WithGroup(name string) slog.Handler {
	return LogHandler{h.Handler.WithGroup(name)}
}
