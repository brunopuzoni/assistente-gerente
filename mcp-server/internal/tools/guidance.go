package tools

import (
	"context"
	"unicode/utf8"

	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/domain"
	"github.com/brunopuzoni/assistente-gerente/mcp-server/internal/store"
)

// guidanceQuery é a pergunta do gerente à base de conhecimento.
type guidanceQuery string

// guidanceLimit é o total de trechos de search_guidance, somando as duas
// seções.
type guidanceLimit int

const defaultGuidanceLimit guidanceLimit = 5

// passageRank é a posição de um trecho no ranking único das duas seções.
type passageRank int

type guidanceInput struct {
	Query guidanceQuery `json:"query" jsonschema:"a pergunta em linguagem natural"`
	Limit guidanceLimit `json:"limit,omitempty" jsonschema:"total de trechos somando as duas seções, de 1 a 8"`
}

type guidanceOutput struct {
	Found       bool            `json:"found" jsonschema:"false quando a base não tem trecho relevante para a pergunta"`
	ForCustomer guidanceSection `json:"for_customer"`
	ForManager  guidanceSection `json:"for_manager"`
}

type guidanceSection struct {
	Passages []guidancePassage `json:"passages" jsonschema:"ordenados pelo rank"`
}

type guidancePassage struct {
	ID    domain.PassageID `json:"id" jsonschema:"o id que a fala cita"`
	Title string           `json:"title"`
	Text  string           `json:"text"`
	Rank  passageRank      `json:"rank" jsonschema:"posição no ranking único das duas seções; 1 é o mais relevante"`
}

func (h handlers) searchGuidance(ctx context.Context, req *mcp.CallToolRequest, in guidanceInput) (*mcp.CallToolResult, guidanceOutput, error) {
	sub, err := managerID(ctx, req)
	if err != nil {
		return nil, guidanceOutput{}, err
	}
	limit := in.Limit
	if limit == 0 {
		limit = defaultGuidanceLimit
	}
	ps, err := h.retriever.Search(ctx, string(in.Query), int(limit))
	if err != nil {
		return nil, guidanceOutput{}, toolError(ctx, h.logger, "search_guidance", err)
	}

	out := toGuidanceOutput(ctx, h, ps)
	// A pergunta pode trazer dados da cliente que o gerente digitou, então
	// só o tamanho dela vai para o log.
	h.logger.InfoContext(ctx, "busca na base de conhecimento",
		"tool", "search_guidance",
		"sub", sub,
		"query_chars", utf8.RuneCountInString(string(in.Query)),
		"for_customer", len(out.ForCustomer.Passages),
		"for_manager", len(out.ForManager.Passages),
	)
	return nil, out, nil
}

// toGuidanceOutput separa os trechos nas duas audiências, com o rank do
// ranking único. O retriever já filtra a audiência na consulta; um trecho de
// outra audiência que chegasse aqui seria um defeito, e é descartado em vez
// de sair do servidor.
func toGuidanceOutput(ctx context.Context, h handlers, ps []store.Passage) guidanceOutput {
	out := guidanceOutput{
		ForCustomer: guidanceSection{Passages: []guidancePassage{}},
		ForManager:  guidanceSection{Passages: []guidancePassage{}},
	}
	rank := passageRank(0)
	for _, p := range ps {
		var section *guidanceSection
		switch p.Audience {
		case domain.AudienceCustomer:
			section = &out.ForCustomer
		case domain.AudienceManager:
			section = &out.ForManager
		default:
			h.logger.ErrorContext(ctx, "trecho com audiência não permitida descartado", "tool", "search_guidance", "passage", p.ID)
			continue
		}
		rank++
		section.Passages = append(section.Passages, guidancePassage{ID: p.ID, Title: p.Title, Text: p.Text, Rank: rank})
	}
	out.Found = rank > 0
	return out
}
