package redact

import "testing"

func TestTextMasksRecognizableData(t *testing.T) {
	tests := []struct {
		name, in, want string
	}{
		{"cpf formatado", "Meu CPF é 123.456.789-09.", "Meu CPF é [CPF]."},
		{"cpf sem pontuação", "cpf 12345678909", "cpf [CPF]"},
		{"cnpj", "CNPJ 12.345.678/0001-95 da empresa", "CNPJ [CNPJ] da empresa"},
		{"cartão com espaços", "cartão 4111 1111 1111 1111", "cartão [CARTÃO]"},
		{"cartão colado", "4111111111111111", "[CARTÃO]"},
		{"cartão com hífens", "4111-1111-1111-1111", "[CARTÃO]"},
		{"e-mail", "escreve para helena.d@exemplo.com.br", "escreve para [E-MAIL]"},
		{"chave aleatória", "a chave é 123e4567-e89b-12d3-a456-426614174000", "a chave é [CHAVE PIX]"},
		{"celular com DDD", "liga no (11) 98765-4321", "liga no [TELEFONE]"},
		{"celular com +55", "+55 11 98765-4321", "[TELEFONE]"},
		{"celular sem DDD", "meu número é 98765-4321", "meu número é [TELEFONE]"},
		{"código por SMS", "passei o código que chegou por SMS, 482913", "passei o código que chegou por SMS, [CÓDIGO]"},
		{"código sem acento", "o codigo 4829", "o codigo [CÓDIGO]"},
		{"senha", "a senha do cartão é 1234", "a senha do cartão é [CÓDIGO]"},
		{"token", "Token: 99887766", "Token: [CÓDIGO]"},
		{"conta", "conta 12345-6", "conta [CONTA]"},
		{"agência", "agência nº 0001", "agência nº [CONTA]"},
		{"dois dados", "CPF 123.456.789-09 e código 4829", "CPF [CPF] e código [CÓDIGO]"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if got := Text(tt.in); got != tt.want {
				t.Errorf("Text(%q) = %q, quero %q", tt.in, got, tt.want)
			}
		})
	}
}

// O texto de um atendimento comum tem valores, prazos e horários: nada disso
// pode virar marcador, senão o resumo e a fala perdem o que importa.
func TestTextKeepsOrdinaryNumbers(t *testing.T) {
	tests := []string{
		"Fiz um PIX de R$ 3.500 para o pedreiro da reforma.",
		"O valor é R$ 3.500,00, pago em 08/12/2026 13:06.",
		"A análise termina em até 72 horas.",
		"Ele atende das 9h às 18h, em dias úteis.",
		"Já são 25 horas de espera, desde 2026.",
		"O código do PIX não chegou.",
		"A conta de destino foi aberta há 4 dias.",
		"Mandei R$ 12.000 em 3 vezes.",
	}
	for _, in := range tests {
		t.Run(in, func(t *testing.T) {
			if got := Text(in); got != in {
				t.Errorf("Text(%q) = %q, quero o texto intacto", in, got)
			}
		})
	}
}
