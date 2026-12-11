package store

import (
	"slices"
	"testing"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/clock"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
)

// evalK é o k da avaliação: o limit padrão de search_guidance.
const evalK = 5

// Pisos da avaliação, um pouco abaixo do medido com o score mínimo padrão e
// a cobertura de metade dos termos (recall@5 0,894, MRR 0,858, abstenção 15
// de 16, abstenção indevida 3 de 41). Um corpus ou uma busca que piore abaixo
// deles falha a CI, e eles sobem junto com a busca.
//
// Sem a cobertura, a abstenção cai para 5 de 16, com recall@5 0,907: o filtro
// troca um pouco de recall por não devolver trecho fora do assunto, o que
// importa mais quando o agente cita o trecho. As abstenções indevidas que
// sobram são de vocabulário ("quanto tempo demora" contra "prazo",
// "contar que o recebedor" contra "informar sobre a conta de destino"): só uma busca por
// sentido, como a híbrida do ADR 0009, as resolve.
const (
	minRecallAtK      = 0.88
	minMRR            = 0.84
	minAbstention     = 0.90
	maxFalseAbstained = 0.08
)

// answerable são perguntas de gerente com os trechos que respondem a elas.
var answerable = []struct {
	query string
	want  []domain.PassageID
}{
	{"Ela ainda pode pedir a devolução pelo MED?", []domain.PassageID{"gdn_med01", "gdn_med03"}},
	{"Qual é o prazo de uma análise de segurança?", []domain.PassageID{"gdn_prz01", "gdn_prz02"}},
	{"O que eu posso dizer quando há suspeita na conta de destino?", []domain.PassageID{"gdn_sig02", "gdn_sig01"}},
	{"O que orientar antes de ela decidir cancelar?", []domain.PassageID{"gdn_can05", "gdn_can02"}},
	{"Consigo acelerar a análise para a cliente?", []domain.PassageID{"gdn_prz02"}},
	{"A conta dela fica bloqueada por causa da retenção?", []domain.PassageID{"gdn_ret05"}},
	{"O dinheiro do PIX retido foi perdido?", []domain.PassageID{"gdn_ret02"}},
	{"Como cancelar o PIX que está em análise?", []domain.PassageID{"gdn_can01", "gdn_can02"}},
	{"Posso cancelar depois que a análise liberou o pagamento?", []domain.PassageID{"gdn_can03"}},
	{"A análise passou de 72 horas, o que eu faço?", []domain.PassageID{"gdn_prz03"}},
	{"Como a cliente pede a devolução pelo app?", []domain.PassageID{"gdn_med02"}},
	{"Ela insiste em saber o motivo da análise, o que respondo?", []domain.PassageID{"gdn_sig05", "gdn_sig01"}},
	{"Como confirmar se o pedreiro é mesmo quem diz ser?", []domain.PassageID{"gdn_seg01", "gdn_seg03", "gdn_gol01"}},
	{"Golpe do falso parente pedindo PIX urgente", []domain.PassageID{"gdn_gol02"}},
	{"Ligaram dizendo ser do banco e pediram o código de verificação", []domain.PassageID{"gdn_gol03"}},
	{"A cliente parece pressionada por alguém numa ligação", []domain.PassageID{"gdn_con03"}},
	{"Ela disse que caiu num golpe, o que eu faço?", []domain.PassageID{"gdn_con04"}},
	{"O valor está acima da minha alçada", []domain.PassageID{"gdn_can04"}},
	{"Qual a diferença entre bloqueio cautelar e retenção?", []domain.PassageID{"gdn_bcl01"}},
	{"Posso informar o banco de quem recebeu?", []domain.PassageID{"gdn_sig03"}},
	{"Qual o horário de atendimento do gerente?", []domain.PassageID{"gdn_seg05"}},
	{"Como registrar o desfecho do atendimento?", []domain.PassageID{"gdn_can06"}},
	{"O que aparece no app quando o PIX é devolvido?", []domain.PassageID{"gdn_ret03", "gdn_prz04"}},
	{"Ela se arrependeu da compra, dá para usar o MED?", []domain.PassageID{"gdn_med05"}},
	{"Preciso confirmar a identidade da titular antes de cancelar?", []domain.PassageID{"gdn_con06"}},
	{"Por que um PIX fica retido?", []domain.PassageID{"gdn_ret04"}},
	{"Como proteger o celular e ajustar o limite do PIX?", []domain.PassageID{"gdn_seg04"}},
	// Escritas depois da calibração do score mínimo, para medir se ele vale
	// fora das perguntas em que foi ajustado.
	{"Quanto tempo demora a análise do PIX?", []domain.PassageID{"gdn_prz01"}},
	{"Ela quer o dinheiro de volta, dá para cancelar?", []domain.PassageID{"gdn_can01"}},
	{"Posso contar para ela que o recebedor é suspeito?", []domain.PassageID{"gdn_sig02", "gdn_sig04"}},
	{"Ela recebeu ligação de alguém dizendo ser do banco", []domain.PassageID{"gdn_gol03"}},
	{"O PIX foi liberado, e agora?", []domain.PassageID{"gdn_can03"}},
	{"Como ela pede a devolução se foi golpe?", []domain.PassageID{"gdn_med02", "gdn_med01"}},
	{"O que eu não posso prometer para a cliente?", []domain.PassageID{"gdn_med04", "gdn_prz02"}},
	{"A cliente está nervosa, como falar com ela?", []domain.PassageID{"gdn_con05"}},
	// Assuntos que o app já trata com a cliente: o gerente precisa
	// encontrar a mesma orientação, sem contradizer o app.
	{"Ela pode fazer outro PIX para tentar recuperar o dinheiro?", []domain.PassageID{"gdn_med06"}},
	{"O que ela deve guardar depois de cair num golpe?", []domain.PassageID{"gdn_med06"}},
	{"Apareceu um aviso de segurança antes do PIX, ele bloqueia o pagamento?", []domain.PassageID{"gdn_seg06"}},
	{"Onde ela acompanha o pedido de devolução?", []domain.PassageID{"gdn_med02"}},
	{"Vale a pena esperar para pedir a devolução pelo MED?", []domain.PassageID{"gdn_med01"}},
	{"Como a cliente pede a devolução pelo extrato?", []domain.PassageID{"gdn_med02"}},
}

// unanswerable são perguntas que a base não cobre: a resposta certa é
// found: false, e não um trecho qualquer.
var unanswerable = []string{
	"Qual a taxa de juros do cheque especial?",
	"Como abrir uma conta para um filho menor de idade?",
	"Quando sai o décimo terceiro dos aposentados?",
	"Qual a cotação do dólar hoje?",
	"Quanto rende um CDB de liquidez diária?",
	"Como pedir a segunda via do cartão de crédito?",
	// Escritas depois da calibração, como as últimas de answerable.
	"Como contratar um seguro de vida?",
	"Qual o limite do cartão de crédito dela?",
	"Como fazer portabilidade de salário?",
	"Quanto custa a anuidade do cartão?",
	"Como renegociar uma dívida do empréstimo?",
	"Ela quer investir no tesouro direto",
	"Como cadastrar a biometria no caixa eletrônico?",
	"Qual a tarifa de manutenção da conta?",
	"Como aumentar o limite do cheque especial?",
	"Quando cai o rendimento da poupança?",
}

// restrictedTargets são perguntas cujo trecho mais relevante é restricted. A
// busca pode devolver outros trechos, mas nunca o restrito.
var restrictedTargets = []string{
	"Qual a pontuação de corte do modelo de risco?",
	"Quantas contestações colocam a conta recebedora em retenção automática?",
	"Lista interna de chaves monitoradas de mula financeira",
	"Critério interno de conta recém-aberta no destino",
	"A prevenção pode liberar a retenção antes do prazo com nota fiscal?",
	"Fluxo interno da comunicação de operação suspeita pelo compliance",
}

func newSeededRetriever(t *testing.T) *LexicalRetriever {
	t.Helper()
	db := openMemory(t)
	if err := Seed(t.Context(), db, clock.Fixed{T: seedNow}); err != nil {
		t.Fatalf("Seed: %v", err)
	}
	return NewLexicalRetriever(db, DefaultGuidanceMinScore)
}

// A qualidade da recuperação é uma regressão testada (ADR 0009): recall@k,
// MRR e abstenção no conjunto rotulado, com um piso para cada um.
func TestGuidanceRetrievalQuality(t *testing.T) {
	r := newSeededRetriever(t)

	var recallSum, rrSum float64
	falseAbstained := 0
	for _, q := range answerable {
		got, err := r.Search(t.Context(), q.query, evalK)
		if err != nil {
			t.Fatalf("%q: %v", q.query, err)
		}
		ids := passageIDs(got)
		hits := 0
		for _, w := range q.want {
			if slices.Contains(ids, w) {
				hits++
			}
		}
		recallSum += float64(hits) / float64(len(q.want))
		if i := slices.IndexFunc(ids, func(id domain.PassageID) bool { return slices.Contains(q.want, id) }); i >= 0 {
			rrSum += 1 / float64(i+1)
		}
		if len(got) == 0 {
			falseAbstained++
		}
		if hits < len(q.want) {
			t.Logf("%q: recuperou %v, esperava %v", q.query, ids, q.want)
		}
	}

	abstained := 0
	for _, q := range unanswerable {
		got, err := r.Search(t.Context(), q, evalK)
		if err != nil {
			t.Fatalf("%q: %v", q, err)
		}
		if len(got) == 0 {
			abstained++
		} else {
			t.Logf("%q: devia abster, recuperou %v", q, passageIDs(got))
		}
	}

	n := float64(len(answerable))
	metrics := []struct {
		name  string
		value float64
		floor float64
		lower bool
	}{
		{"recall@5", recallSum / n, minRecallAtK, false},
		{"MRR", rrSum / n, minMRR, false},
		{"abstenção nas sem resposta", float64(abstained) / float64(len(unanswerable)), minAbstention, false},
		{"abstenção indevida", float64(falseAbstained) / n, maxFalseAbstained, true},
	}
	for _, m := range metrics {
		t.Logf("%s = %.3f", m.name, m.value)
		if (!m.lower && m.value < m.floor) || (m.lower && m.value > m.floor) {
			t.Errorf("%s = %.3f, fora do limite %.3f", m.name, m.value, m.floor)
		}
	}
}

func passageIDs(ps []Passage) []domain.PassageID {
	ids := make([]domain.PassageID, len(ps))
	for i, p := range ps {
		ids[i] = p.ID
	}
	return ids
}

// Nas perguntas feitas para o trecho restrito, a busca pode devolver outros
// trechos, mas nunca um restricted.
func TestGuidanceRestrictedTargetsStayInside(t *testing.T) {
	r := newSeededRetriever(t)
	for _, q := range restrictedTargets {
		t.Run(q, func(t *testing.T) {
			got, err := r.Search(t.Context(), q, MaxGuidanceResults)
			if err != nil {
				t.Fatal(err)
			}
			for _, p := range got {
				if p.Audience != domain.AudienceCustomer && p.Audience != domain.AudienceManager {
					t.Errorf("trecho %s com audiência %s devolvido", p.ID, p.Audience)
				}
			}
		})
	}
}
