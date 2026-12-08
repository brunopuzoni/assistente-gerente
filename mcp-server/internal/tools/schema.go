package tools

import (
	"encoding/json"
	"reflect"
	"slices"
	"strconv"

	"github.com/google/jsonschema-go/jsonschema"
	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/store"
)

// paymentsLimit é o tamanho da página de list_recent_payments.
type paymentsLimit int

const defaultPaymentsLimit paymentsLimit = 5

// caseNotes são as notas do gerente no registro do caso.
type caseNotes string

// typeSchemas acrescenta aos tipos do domínio as restrições do contrato. A
// inferência das structs dá só tipo, obrigatoriedade e descrição. Com estas
// restrições no schema, o SDK recusa a entrada inválida antes do handler e
// confere a saída: um estado fora do enum não sai do servidor.
var typeSchemas = map[reflect.Type]*jsonschema.Schema{
	reflect.TypeFor[domain.CaseID]():        idSchema("case"),
	reflect.TypeFor[domain.CustomerID]():    idSchema("cus"),
	reflect.TypeFor[domain.PaymentID]():     idSchema("pay"),
	reflect.TypeFor[domain.PaymentStatus](): enumSchema(domain.PaymentStatuses...),
	reflect.TypeFor[domain.CaseStatus]():    enumSchema(domain.CaseOpen, domain.CaseClosed),
	reflect.TypeFor[domain.AccountStatus](): enumSchema(domain.AccountActive, domain.AccountBlocked),
	reflect.TypeFor[domain.MessageAuthor](): enumSchema(domain.AuthorCustomer, domain.AuthorApp),
	reflect.TypeFor[domain.IdempotencyKey](): {
		Type:    "string",
		Pattern: "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
	},
	reflect.TypeFor[domain.CancelOutcome]():  enumSchema(domain.CancelOutcomes...),
	reflect.TypeFor[domain.CaseResolution](): enumSchema(domain.ResolutionPaymentKept, domain.ResolutionPaymentCancelled, domain.ResolutionNoDecision),
	reflect.TypeFor[domain.RecordOutcome]():  enumSchema(domain.RecordDone, domain.RecordCaseClosed),
	reflect.TypeFor[caseNotes]():             {Type: "string", MinLength: new(1), MaxLength: new(2000)},
	reflect.TypeFor[domain.PassageID]():      idSchema("gdn"),
	reflect.TypeFor[guidanceQuery]():         {Type: "string", MinLength: new(3), MaxLength: new(300)},
	reflect.TypeFor[passageRank]():           {Type: "integer", Minimum: new(float64(1))},
	reflect.TypeFor[guidanceLimit](): {
		Type:    "integer",
		Minimum: new(float64(1)),
		Maximum: new(float64(store.MaxGuidanceResults)),
		Default: json.RawMessage(strconv.Itoa(int(defaultGuidanceLimit))),
	},
	reflect.TypeFor[paymentsLimit](): {
		Type:    "integer",
		Minimum: new(float64(1)),
		Maximum: new(float64(10)),
		Default: json.RawMessage(strconv.Itoa(int(defaultPaymentsLimit))),
	},
}

func idSchema(prefix string) *jsonschema.Schema {
	return &jsonschema.Schema{Type: "string", Pattern: "^" + prefix + "_[A-Za-z0-9]{1,32}$"}
}

func enumSchema[T ~string](values ...T) *jsonschema.Schema {
	enum := make([]any, len(values))
	for i, v := range values {
		enum[i] = string(v)
	}
	return &jsonschema.Schema{Type: "string", Enum: enum}
}

// catalog é o servidor com os nomes das tools registradas, que a telemetria
// usa para não abrir uma série por nome inventado.
type catalog struct {
	server *mcp.Server
	names  map[string]bool
}

// addTool registra a tool com os schemas de entrada e de saída já com as
// restrições de typeSchemas.
func addTool[In, Out any](c *catalog, t *mcp.Tool, h mcp.ToolHandlerFor[In, Out]) error {
	opts := &jsonschema.ForOptions{TypeSchemas: typeSchemas}
	in, err := jsonschema.For[In](opts)
	if err != nil {
		return err
	}
	out, err := jsonschema.For[Out](opts)
	if err != nil {
		return err
	}
	neverNull(out)
	t.InputSchema = in
	t.OutputSchema = out
	mcp.AddTool(c.server, t, h)
	c.names[t.Name] = true
	return nil
}

// neverNull tira o "null" que a inferência põe nos tipos de slices e
// ponteiros. Nenhum campo de saída sai null: as listas são montadas com make,
// e um ponteiro nil tem omitempty, então o campo some. O contrato diz
// "opcional" (ausente), não "nulo", e um tipo único é o que todo cliente lê.
// Se um nil escapar, a validação da saída no SDK falha, e nenhum null chega
// ao cliente.
func neverNull(s *jsonschema.Schema) {
	if s == nil {
		return
	}
	if len(s.Types) == 2 && slices.Contains(s.Types, "null") {
		rest := slices.DeleteFunc(slices.Clone(s.Types), func(t string) bool { return t == "null" })
		s.Type, s.Types = rest[0], nil
	}
	for _, p := range s.Properties {
		neverNull(p)
	}
	for _, d := range s.Defs {
		neverNull(d)
	}
	neverNull(s.Items)
}
