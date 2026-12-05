# ADR 0002: Sem banco de dados — sistemas do banco simulados em memória, atrás de interfaces

- **Status:** substituído pelo [ADR 0004](0004-sqlite-para-os-sistemas-simulados.md)
- **Data:** 2026-12-05

## Contexto

O servidor MCP expõe dados que, num banco de verdade, vêm de vários sistemas: cadastro e carteira do gerente, conta corrente, PIX, antifraude, conversas do app e registro de atendimentos. Cada um desses sistemas já tem a própria API e o próprio armazenamento. Um MCP do assistente do gerente seria um **BFF** na frente deles, não o dono dos dados.

Para a POC, os dados precisam ser:

- **fictícios**, e o mesmo conjunto em toda execução, para a demo ser reproduzível;
- **testáveis**, sem infraestrutura extra;
- **graváveis** em dois pontos: cancelar a transação retida e registrar o atendimento;
- **relativos ao momento da demo**: a transação está retida "desde ontem", e não desde uma data fixa que envelhece.

## Decisão

- **Não usamos banco de dados.** Cada sistema simulado é uma **interface Go** definida pelo domínio. A implementação é em memória, carregada de **fixtures JSON embutidas no binário** (`go:embed`).
- **As escritas ficam em memória**, protegidas por um `sync.Mutex`, porque o servidor HTTP atende requisições concorrentes. Cada escrita também vai para um **log de auditoria append-only** (JSON Lines) com quem fez, o quê, quando e o resultado.
- **Reiniciar o servidor volta ao estado inicial.** Para a demo isso é uma vantagem: toda apresentação começa igual.
- **Relógio injetado.** As fixtures guardam deslocamentos ("retida há 26 horas"), resolvidos contra uma interface `Clock` no carregamento. Os testes usam um relógio fixo.
- **A máquina de estados da transação** (`retida → liberada | cancelada | devolvida`) fica no domínio, não no armazenamento. Qualquer implementação da interface herda as mesmas regras.
- **A classificação por audiência** é aplicada na saída das tools, não gravada nas fixtures. Ela ganha ADR próprio.

## Alternativas consideradas

| Alternativa | Por que não |
|---|---|
| SQLite (driver Go puro, sem CGO) | Consultas reais e persistência, mas acrescenta schema e migração, e o estado sobrevive entre demos (seria preciso um reset). Não reforça a ideia central |
| Postgres no Docker Compose | Infraestrutura a mais, sem ganho para um conjunto de dados pequeno e fixo |
| Arquivos JSON reescritos a cada mudança | Concorrência e risco de corromper o arquivo, sem nenhuma vantagem sobre a memória |

## Consequências

- **Levar para produção** significa implementar as mesmas interfaces como clientes HTTP das APIs reais. As tools e o domínio não mudam.
- O estado se perde ao reiniciar. Isso é aceitável e desejado na POC. Em produção, quem persiste são os sistemas de origem.
- A auditoria fica num arquivo local. Em produção, iria para o sistema de auditoria do banco.
- Os testes das tools usam as mesmas implementações em memória, com fixtures próprias e um relógio fixo.
