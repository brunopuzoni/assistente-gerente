// Package redact mascara, no texto livre, os dados pessoais de formato
// reconhecível antes que ele saia do servidor.
//
// A classificação por audiência decide o que o banco diz. O texto que a
// cliente digita escapa dela: a conversa inteira é da cliente, mas pode trazer
// CPF, cartão ou o código que um golpista pediu, e ela segue para o LLM.
// A máscara cobre só o que tem formato: nome, endereço e contexto pessoal
// passam, e ficam para um DLP de verdade (ADR 0012).
package redact

import "regexp"

type rule struct {
	re   *regexp.Regexp
	repl string
}

// A ordem importa: cada regra vê o texto que a anterior já mascarou. As de
// palavra-chave vêm primeiro, para "código 48291375" virar código e não
// telefone, e o CNPJ vem antes do cartão, que pegaria os 14 dígitos dele. O
// telefone sem +55 vem depois do cartão: antes, pegaria pedaços de um cartão
// escrito com hífens.
var rules = []rule{
	// O número só depois de código, senha, token ou PIN: sem a palavra, um
	// número curto é valor, hora ou prazo.
	{regexp.MustCompile(`(?i)\b(c[óo]digos?|senhas?|token|pin)\b([^\d\n]{0,25}?)\d{4,8}\b`), "${1}${2}[CÓDIGO]"},
	{regexp.MustCompile(`(?i)\b(ag[êe]ncia|conta)(\s*(?:n[º°o]\.?)?\s*:?\s*)\d{3,}(?:-?[\dxX])?\b`), "${1}${2}[CONTA]"},
	{regexp.MustCompile(`[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}`), "[E-MAIL]"},
	{regexp.MustCompile(`\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b`), "[CHAVE PIX]"},
	{regexp.MustCompile(`\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b`), "[CNPJ]"},
	// Com o +55, o telefone tem 13 dígitos e passaria por cartão.
	{regexp.MustCompile(`\+55\s?(?:\(\d{2}\)|\d{2})\s?9?\d{4}-?\d{4}\b`), "[TELEFONE]"},
	{regexp.MustCompile(`\b\d(?:[ -]?\d){12,18}\b`), "[CARTÃO]"},
	{regexp.MustCompile(`\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b`), "[CPF]"},
	{regexp.MustCompile(`(?:\(\d{2}\)\s?|\b\d{2}\s)?\b9?\d{4}-?\d{4}\b`), "[TELEFONE]"},
}

// Text devolve o texto com os dados reconhecíveis trocados por marcadores
// como [CPF] e [CÓDIGO]. O marcador diz o que havia ali: para o gerente e
// para o LLM, saber que a cliente passou um código importa mais que o código.
func Text(s string) string {
	for _, r := range rules {
		s = r.re.ReplaceAllString(s, r.repl)
	}
	return s
}
