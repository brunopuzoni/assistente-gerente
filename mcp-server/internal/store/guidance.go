package store

import (
	"context"
	"database/sql"
	"fmt"
	"slices"
	"strings"
	"unicode"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
)

// Passage é um trecho da base de conhecimento devolvido pela busca. Score é a
// relevância, maior é melhor; serve à ordenação e à abstenção, e não sai do
// servidor.
type Passage struct {
	ID       domain.PassageID
	Audience domain.Audience
	Title    string
	Text     string
	Score    float64
}

// MaxGuidanceResults limita o k de qualquer busca, mesmo que o chamador peça
// mais: o resultado vai para o prompt do agente, e oito trechos já são muito
// texto para um passo do atendimento.
const MaxGuidanceResults = 8

// DefaultGuidanceMinScore é o score mínimo de um trecho, calibrado no
// conjunto rotulado de guidance_eval_test.go. Corta os trechos que só
// coincidem com a pergunta em palavras comuns a quase toda a base, como "PIX"
// e "cliente". Acima de 2,3 o corte começa a descartar a resposta certa de
// perguntas legítimas, como "por que um PIX fica retido?", cujas palavras
// também são as mais comuns da base.
const DefaultGuidanceMinScore = 1.5

// maxQueryTerms limita os termos da expressão do FTS5. A query tem no máximo
// 300 caracteres pelo schema, mas o retriever não depende disso para manter a
// busca barata.
const maxQueryTerms = 24

// candidatePool é quantos trechos a consulta traz antes do filtro de
// cobertura. O filtro descarta trechos depois do LIMIT, então pedir só k
// deixaria vagas vazias que um trecho mais abaixo no ranking preencheria.
const candidatePool = 4 * MaxGuidanceResults

// LexicalRetriever busca na base de conhecimento com o BM25 do FTS5.
type LexicalRetriever struct {
	db       *sql.DB
	minScore float64
}

// NewLexicalRetriever cria o retriever sobre um banco aberto com Open. Um
// trecho com score abaixo de minScore não é devolvido.
func NewLexicalRetriever(db *sql.DB, minScore float64) *LexicalRetriever {
	return &LexicalRetriever{db: db, minScore: minScore}
}

// searchGuidance filtra a audiência no WHERE, junto com o MATCH e o score
// mínimo, antes do ORDER BY e do LIMIT: um trecho restricted nunca disputa
// uma vaga do resultado. A lista de audiências é fixa no SQL, e não um
// parâmetro, para que nenhum chamador consiga pedir o restrito.
//
// O título pesa o dobro do texto, porque resume o assunto do trecho. O bm25
// do FTS5 é negativo (menor é melhor); com o sinal trocado, o score cresce
// com a relevância. O p.id desempata para que o resultado seja estável.
const searchGuidance = `
	SELECT p.id, p.audience, p.title, p.text, -bm25(guidance_fts, 2.0, 1.0) AS score
	FROM guidance_fts
	JOIN guidance_passages p ON p.rowid = guidance_fts.rowid
	WHERE guidance_fts MATCH ?
	  AND p.audience IN ('customer', 'manager')
	  AND -bm25(guidance_fts, 2.0, 1.0) >= ?
	ORDER BY score DESC, p.id
	LIMIT ?`

// Search devolve até k trechos que o gerente pode ler, do mais para o menos
// relevante. A query é texto em linguagem natural, nunca sintaxe do FTS5.
// Nenhum trecho acima do score mínimo e da cobertura mínima dá uma lista
// vazia, e não erro.
func (r *LexicalRetriever) Search(ctx context.Context, query string, k int) ([]Passage, error) {
	k = min(max(k, 1), MaxGuidanceResults)
	terms := queryTerms(query)
	if len(terms) == 0 {
		return []Passage{}, nil
	}

	rows, err := r.db.QueryContext(ctx, searchGuidance, matchTerms(terms), r.minScore, candidatePool)
	if err != nil {
		return nil, fmt.Errorf("buscar na base de conhecimento: %w", err)
	}
	defer func() { _ = rows.Close() }()

	passages := []Passage{}
	for rows.Next() && len(passages) < k {
		var p Passage
		if err := rows.Scan(&p.ID, &p.Audience, &p.Title, &p.Text, &p.Score); err != nil {
			return nil, fmt.Errorf("buscar na base de conhecimento: %w", err)
		}
		if coversHalf(terms, p) {
			passages = append(passages, p)
		}
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("buscar na base de conhecimento: %w", err)
	}
	return passages, nil
}

// coversHalf diz se o trecho tem pelo menos metade dos termos da pergunta.
// O score mínimo sozinho não basta para a abstenção: o BM25 não é comparável
// entre perguntas, e uma única palavra rara da pergunta ("especial",
// "cartão") dá a um trecho fora do assunto um score maior que o da resposta
// certa a uma pergunta feita só de palavras comuns da base. Exigir metade
// dos termos descarta o trecho que coincide numa palavra só. A recíproca
// também vale: numa pergunta de um termo, a cobertura é sempre total, e é o
// score mínimo que corta a coincidência fraca.
func coversHalf(terms []string, p Passage) bool {
	words := strings.FieldsFunc(foldText(p.Title+" "+p.Text), notWordRune)
	hits := 0
	for _, t := range terms {
		if slices.ContainsFunc(words, func(w string) bool { return strings.HasPrefix(w, t) }) {
			hits++
		}
	}
	return 2*hits >= len(terms)
}

// queryTerms tira da pergunta os prefixos que a busca usa, sem repetição e
// sem palavras vazias. Cada termo sai só com letras e dígitos.
func queryTerms(query string) []string {
	seen := map[string]bool{}
	var terms []string
	for _, word := range strings.FieldsFunc(foldText(query), notWordRune) {
		if len([]rune(word)) < 2 || stopwords[word] {
			continue
		}
		stem := stemPrefix(word)
		if seen[stem] {
			continue
		}
		seen[stem] = true
		terms = append(terms, stem)
		if len(terms) == maxQueryTerms {
			break
		}
	}
	return terms
}

// matchTerms monta a expressão do FTS5. Cada termo vai entre aspas, então
// aspas, operadores, parênteses e palavras como NEAR ou NOT na pergunta não
// viram sintaxe.
//
// Os termos se juntam com OR: com AND, uma palavra da pergunta ausente do
// trecho o eliminaria, e o BM25 já dá mais score a quem tem mais termos.
func matchTerms(terms []string) string {
	quoted := make([]string, len(terms))
	for i, t := range terms {
		quoted[i] = `"` + t + `"*`
	}
	return strings.Join(quoted, " OR ")
}

// notWordRune separa as palavras como o tokenizador unicode61 do índice:
// tudo que não é letra nem dígito.
func notWordRune(r rune) bool {
	return !unicode.IsLetter(r) && !unicode.IsDigit(r)
}

// stemPrefix reduz a palavra a um prefixo para a busca por prefixo do FTS5,
// no lugar de um stemmer de português, que o SQLite não tem: "prazos" busca
// praz*, que acha "prazo"; "cancelar" busca cancel*, que acha
// "cancelamento", e "bloqueada" busca bloque*, que acha "bloqueia". Tira o
// plural e a vogal final e corta em 6 letras, o bastante para não juntar
// palavras de assuntos diferentes num corpus pequeno.
func stemPrefix(word string) string {
	r := []rune(word)
	if len(r) > 3 && r[len(r)-1] == 's' {
		r = r[:len(r)-1]
	}
	if len(r) > 3 && strings.ContainsRune("aeo", r[len(r)-1]) {
		r = r[:len(r)-1]
	}
	if len(r) > 6 {
		r = r[:6]
	}
	return string(r)
}

// foldText põe em minúsculas e tira os acentos do português, como o
// tokenizador do índice faz com o texto dos trechos. O prefixo de uma busca
// por prefixo não passa pelo tokenizador: "devoluç*" não acharia "devolução"
// indexada como "devolucao".
func foldText(s string) string {
	var b strings.Builder
	b.Grow(len(s))
	for _, r := range strings.ToLower(s) {
		switch r {
		case 'á', 'à', 'â', 'ã', 'ä':
			r = 'a'
		case 'é', 'è', 'ê', 'ë':
			r = 'e'
		case 'í', 'ì', 'î', 'ï':
			r = 'i'
		case 'ó', 'ò', 'ô', 'õ', 'ö':
			r = 'o'
		case 'ú', 'ù', 'û', 'ü':
			r = 'u'
		case 'ç':
			r = 'c'
		}
		b.WriteRune(r)
	}
	return b.String()
}

// stopwords são palavras vazias do português, já sem acento. Sem elas, "o que"
// e "para a" de uma pergunta dariam score a quase todo trecho.
var stopwords = func() map[string]bool {
	words := strings.Fields(`
		a o as os um uma uns umas ao aos
		de da do das dos em na no nas nos num numa
		por pela pelo pelas pelos para pra com sem sobre entre ate apos
		e ou mas nem que se como quando onde qual quais quanto quanta quantos quantas quem porque
		eu voce ela ele elas eles nos me te lhe lhes se
		meu minha meus minhas seu sua seus suas dela dele delas deles
		isso isto esse essa esses essas este esta estes estas aquele aquela aquilo
		ja nao sim mais menos muito pouco tambem ainda so entao agora depois antes
		mesmo mesma mesmos mesmas
		ser sou era foi sao esta estao estava ter tem tinha teve ha
		pode posso podem devo deve vai vou fazer faco fica ficar
		dizer digo diz falar falo saber sei quer quero precisa preciso`)
	m := make(map[string]bool, len(words))
	for _, w := range words {
		m[w] = true
	}
	return m
}()
