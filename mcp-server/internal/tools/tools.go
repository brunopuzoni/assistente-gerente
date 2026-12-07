// Package tools expõe ao agente as tools MCP do atendimento, conforme o
// contrato em docs/contrato-das-tools.md.
//
// As structs de saída de cada tool são o contrato da audiência: todo campo de
// negócio está em ForCustomer ou em ForManager, e não há onde colocar um dado
// restrito.
package tools

import (
	"context"
	"errors"
	"log/slog"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/store"
)

// ServerName é o nome que o servidor anuncia no initialize.
const ServerName = "assistente-gerente"

// instructions vão ao cliente MCP no initialize. As regras críticas também
// estão na descrição de cada tool, porque nem todo cliente repassa as
// instructions ao modelo.
const instructions = `Servidor do assistente do gerente num atendimento. Todos os dados são fictícios.

Toda resposta de leitura tem três partes:
- id: identificador opaco, para encadear chamadas;
- for_customer: o que pode ser dito à cliente;
- for_manager: o que só o gerente vê. Nunca repasse for_manager à cliente, nem com outras palavras.
Dados restritos não saem deste servidor.

cancel_held_payment e record_case mudam dados: só são chamadas depois da aprovação explícita do gerente, com a idempotency_key gerada junto com a proposta. Uma recusa (not_held, over_limit...) é resultado, não erro.

Comece por get_handoff com o case_id do atendimento e use os ids de for_manager nas outras tools.
Um id fora da carteira do gerente responde "não encontrado", igual a um id inexistente. Não tente adivinhar outros ids.`

// Store é o que as tools usam dos sistemas simulados.
type Store interface {
	Case(ctx context.Context, managerID string, id domain.CaseID) (store.Case, error)
	Customer(ctx context.Context, managerID string, id domain.CustomerID) (store.Customer, error)
	Payment(ctx context.Context, managerID string, id domain.PaymentID) (store.Payment, error)
	RecentPayments(ctx context.Context, managerID string, customerID domain.CustomerID, limit int) ([]store.Payment, error)
	CancelHeldPayment(ctx context.Context, managerID string, caseID domain.CaseID, paymentID domain.PaymentID, key domain.IdempotencyKey) (store.CancelResult, bool, error)
	RecordCase(ctx context.Context, managerID string, caseID domain.CaseID, resolution domain.CaseResolution, notes string, key domain.IdempotencyKey) (store.RecordResult, bool, error)
}

// NewServer monta o servidor MCP com as tools e o log por chamada.
func NewServer(logger *slog.Logger, st Store, version string) (*mcp.Server, error) {
	s := mcp.NewServer(
		&mcp.Implementation{Name: ServerName, Version: version},
		&mcp.ServerOptions{Logger: logger, Instructions: instructions},
	)
	s.AddReceivingMiddleware(logCalls(logger, version))
	if err := registerTools(s, handlers{store: st, logger: logger}); err != nil {
		return nil, err
	}
	return s, nil
}

// handlers guarda as dependências das tools. Os handlers ficam nos arquivos
// de cada entidade (case.go, customer.go, payment.go).
type handlers struct {
	store  Store
	logger *slog.Logger
}

// brt é o fuso das datas devolvidas. O Brasil não tem horário de verão desde
// 2019, então um fuso fixo basta e dispensa embutir a base de fusos.
var brt = time.FixedZone("BRT", -3*60*60)

// registerTools é o catálogo: todas as tools do servidor, num lugar só.
func registerTools(s *mcp.Server, h handlers) error {
	// Leitura: não muda nada e não sai do sistema, então o cliente MCP não
	// precisa pedir aprovação a cada chamada.
	readOnly := &mcp.ToolAnnotations{ReadOnlyHint: true, OpenWorldHint: new(false)}
	const audience = " for_customer pode ser dito à cliente; for_manager é só para o gerente e nunca vai à cliente."

	return errors.Join(
		addTool(s, &mcp.Tool{
			Name:        "get_handoff",
			Description: "O atendimento encaminhado pelo app: a conversa da cliente com o app e os ids da cliente e da transação. Comece por aqui." + audience,
			Annotations: readOnly,
		}, h.getHandoff),
		addTool(s, &mcp.Tool{
			Name:        "get_customer",
			Description: "A cliente: nome, situação da conta e relacionamento." + audience,
			Annotations: readOnly,
		}, h.getCustomer),
		addTool(s, &mcp.Tool{
			Name:        "get_payment",
			Description: "Uma transação: valor, recebedor, estado e, se estiver retida, o prazo da análise." + audience,
			Annotations: readOnly,
		}, h.getPayment),
		addTool(s, &mcp.Tool{
			Name:        "list_recent_payments",
			Description: "As transações mais recentes da cliente, para perguntas sobre a conta. Para uma transação específica, prefira get_payment." + audience,
			Annotations: readOnly,
		}, h.listRecentPayments),
		addTool(s, &mcp.Tool{
			Name:        "cancel_held_payment",
			Description: "Cancela a transação retida do caso, e o valor volta para a cliente. Só depois da aprovação explícita do gerente. O servidor confere o caso aberto, a titularidade, a alçada e se a transação ainda está retida; uma recusa volta em outcome, com o estado real em current_status. Repita a mesma idempotency_key numa nova tentativa.",
			Annotations: &mcp.ToolAnnotations{DestructiveHint: new(true), IdempotentHint: true, OpenWorldHint: new(false)},
		}, h.cancelHeldPayment),
		addTool(s, &mcp.Tool{
			Name:        "record_case",
			Description: "Registra o desfecho do atendimento e encerra o caso. Só depois da aprovação explícita do gerente. As notes são só para o gerente. Depois do registro, cancel_held_payment nesse caso devolve case_closed. Repita a mesma idempotency_key numa nova tentativa.",
			Annotations: &mcp.ToolAnnotations{DestructiveHint: new(false), IdempotentHint: true, OpenWorldHint: new(false)},
		}, h.recordCase),
	)
}

// O texto destes erros chega ao cliente MCP e, no passo com autonomia, ao
// LLM. Por isso nenhum deles carrega detalhe interno.
var (
	errNotFound   = errors.New("não encontrado")
	errInternal   = errors.New("falha interna ao consultar os dados; tente de novo")
	errNoIdentity = errors.New("chamada sem identidade do gerente")
	errKeyReused  = errors.New("idempotency_key já usada com outra entrada; gere uma chave nova para uma ação nova")
)

// managerID lê o gerente do token validado pelo middleware de autenticação.
func managerID(req *mcp.CallToolRequest) (string, error) {
	if req.Extra == nil || req.Extra.TokenInfo == nil || req.Extra.TokenInfo.UserID == "" {
		return "", errNoIdentity
	}
	return req.Extra.TokenInfo.UserID, nil
}

// toolError troca o erro do store pelo texto que pode sair do servidor. O
// detalhe de uma falha de verdade fica só no log.
func toolError(ctx context.Context, logger *slog.Logger, tool string, err error) error {
	switch {
	case errors.Is(err, store.ErrNotFound):
		return errNotFound
	case errors.Is(err, store.ErrKeyReused):
		return errKeyReused
	}
	logger.ErrorContext(ctx, "falha na tool", "tool", tool, "err", err)
	return errInternal
}

// logCalls grava uma linha por chamada de tool. Fica num middleware, e não em
// cada handler, para que nenhuma tool nova fique sem log.
func logCalls(logger *slog.Logger, version string) mcp.Middleware {
	return func(next mcp.MethodHandler) mcp.MethodHandler {
		return func(ctx context.Context, method string, req mcp.Request) (mcp.Result, error) {
			call, ok := req.(*mcp.CallToolRequest)
			if !ok {
				return next(ctx, method, req)
			}
			start := time.Now()
			res, err := next(ctx, method, req)

			sub := ""
			if extra := req.GetExtra(); extra != nil && extra.TokenInfo != nil {
				sub = extra.TokenInfo.UserID
			}
			outcome := "ok"
			if err != nil {
				outcome = "error"
			} else if r, ok := res.(*mcp.CallToolResult); ok && r.IsError {
				outcome = "tool_error"
			}
			logger.InfoContext(ctx, "tool chamada",
				"tool", call.Params.Name,
				"sub", sub,
				"duration_ms", time.Since(start).Milliseconds(),
				"outcome", outcome,
				"version", version,
			)
			return res, err
		}
	}
}
