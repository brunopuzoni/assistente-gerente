// Package domain reúne os tipos do atendimento e as regras que decidem o que
// cada audiência vê de um mesmo fato.
package domain

// Identificadores opacos. São tipos próprios para que os schemas das tools
// tenham o formato de cada um, e para que o compilador não deixe trocar um
// pelo outro.
type (
	// CaseID identifica um atendimento (case_...).
	CaseID string
	// CustomerID identifica uma cliente (cus_...).
	CustomerID string
	// PaymentID identifica uma transação (pay_...).
	PaymentID string
	// PassageID identifica um trecho da base de conhecimento (gdn_...).
	PassageID string
	// IdempotencyKey identifica uma ação com efeito (UUID em texto). Nasce
	// com a proposta da ação no agente e se repete nas novas tentativas.
	IdempotencyKey string
)

// PaymentStatus é o estado da transação.
type PaymentStatus string

// Estados da transação.
const (
	PaymentHeld      PaymentStatus = "held"
	PaymentReleased  PaymentStatus = "released"
	PaymentCancelled PaymentStatus = "cancelled"
	PaymentReturned  PaymentStatus = "returned"
)

// PaymentStatuses lista os estados válidos, na ordem do contrato.
var PaymentStatuses = []PaymentStatus{PaymentHeld, PaymentReleased, PaymentCancelled, PaymentReturned}

// CaseStatus é o estado do atendimento.
type CaseStatus string

// Estados do atendimento.
const (
	CaseOpen   CaseStatus = "open"
	CaseClosed CaseStatus = "closed"
)

// CancelOutcome é o resultado de cancel_held_payment. Só cancelled muda a
// transação; os outros são recusas, devolvidas como resultado e não como erro.
type CancelOutcome string

// Resultados do cancelamento, na ordem das pré-condições do contrato.
const (
	CancelDone       CancelOutcome = "cancelled"
	CancelCaseClosed CancelOutcome = "case_closed"
	CancelNotInCase  CancelOutcome = "not_in_case"
	CancelOverLimit  CancelOutcome = "over_limit"
	CancelNotHeld    CancelOutcome = "not_held"
)

// CancelOutcomes lista os resultados válidos do cancelamento.
var CancelOutcomes = []CancelOutcome{CancelDone, CancelNotHeld, CancelOverLimit, CancelCaseClosed, CancelNotInCase}

// CaseResolution é o desfecho do atendimento que o gerente registra.
type CaseResolution string

// Desfechos do atendimento.
const (
	ResolutionPaymentKept      CaseResolution = "payment_kept"
	ResolutionPaymentCancelled CaseResolution = "payment_cancelled"
	ResolutionNoDecision       CaseResolution = "no_decision"
)

// RecordOutcome é o resultado de record_case.
type RecordOutcome string

// Resultados do registro.
const (
	RecordDone       RecordOutcome = "recorded"
	RecordCaseClosed RecordOutcome = "case_closed"
)

// AccountStatus é a situação da conta da cliente.
type AccountStatus string

// Situações da conta.
const (
	AccountActive  AccountStatus = "active"
	AccountBlocked AccountStatus = "blocked"
)

// MessageAuthor diz quem escreveu uma mensagem da conversa com o app.
type MessageAuthor string

// Autores possíveis.
const (
	AuthorCustomer MessageAuthor = "customer"
	AuthorApp      MessageAuthor = "app"
)

// Audience é a classificação de um trecho da base de conhecimento.
type Audience string

// Audiências de um trecho. Um trecho restricted fica no servidor: nenhuma
// busca o devolve.
const (
	AudienceCustomer   Audience = "customer"
	AudienceManager    Audience = "manager"
	AudienceRestricted Audience = "restricted"
)

// StatusLabel é o estado da transação na redação para a cliente. O servidor
// decide essa redação para que o LLM nunca precise traduzir um estado interno.
func StatusLabel(s PaymentStatus) string {
	switch s {
	case PaymentHeld:
		return "Em análise"
	case PaymentReleased:
		return "Concluída"
	case PaymentCancelled:
		return "Cancelada"
	case PaymentReturned:
		return "Devolvida"
	default:
		return "Em processamento"
	}
}

// HoldReason é o motivo da retenção na redação para o gerente. Ele recebe só
// se a conta de destino tem alertas, e não quais: o detalhe é restrito e o
// gerente precisa saber apenas que há risco.
func HoldReason(destinationHasAlerts bool) string {
	if destinationHasAlerts {
		return "Alertas registrados na conta de destino"
	}
	return "Análise de segurança de rotina"
}
