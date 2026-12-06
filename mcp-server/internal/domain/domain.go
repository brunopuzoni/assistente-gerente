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
