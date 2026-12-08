# ADR 0010: Telemetria com OpenTelemetry, seguindo a convenção de MCP

- **Status:** aceito
- **Data:** 2026-12-08

## Contexto

O servidor MCP grava uma linha de log por chamada de tool, e o agente uma por chamada ao LLM. Isso basta para depurar uma chamada, mas não para decidir: qual tool falha mais, qual é lenta, quantas ações o banco recusa e por quê. Essas perguntas pedem métricas agregadas e um trace que siga uma fala do gerente até a tool que ela acionou.

Restrições:

- **Os dados do atendimento não podem vazar pela telemetria.** Argumentos e resultados de tool têm dados da cliente e o que só o gerente sabe. A telemetria é mais um lugar para onde os dados iriam.
- **Cardinalidade.** Um id de cliente ou de caso como atributo de métrica cria uma série por atendimento.
- **Testes e CI não podem depender de um coletor.**
- **A demo é local.** Quem roda o projeto precisa ver os painéis sem montar infraestrutura.

## Decisão

**OpenTelemetry, seguindo as convenções semânticas de GenAI para MCP**, fixadas na versão [v0.1.0](https://github.com/open-telemetry/semantic-conventions-genai/blob/v0.1.0/docs/gen-ai/mcp.md). As convenções estão em status *Development*: os nomes podem mudar, e a versão fixada diz qual seguimos.

**No servidor MCP**, um middleware para todo método MCP (substitui o log por chamada, que passa a sair dele):

- **Métrica `mcp.server.operation.duration`**, um histograma em segundos, com `mcp.method.name`, `gen_ai.tool.name`, `gen_ai.operation.name` (`execute_tool`) e `error.type`. Dele saem o volume, a taxa de erro e a latência, no geral e por tool.
- **Span** `tools/call {tool}`, do tipo `SERVER`, com o pai lido do `traceparent` em `params._meta`, como a convenção pede. O trace segue do agente ao servidor pelo próprio MCP, e não pelo HTTP.

**O que conta como erro.** Segue a convenção: `error.type` só existe quando a operação falha. Um erro JSON-RPC (método ou tool desconhecida) leva o código. Uma tool que devolve `isError` leva `_OTHER`, o que inclui "não encontrado" (inexistente ou de outra carteira), entrada fora do schema, chave reusada e falha interna.

**O desfecho, num atributo nosso:** `assistente.tool.outcome`, com valores fixos: `ok`, `refused`, `not_found`, `invalid_input`, `key_reused`, `no_identity`, `internal` e `protocol_error` (o erro JSON-RPC). Uma recusa de negócio (`not_held`, `over_limit`, `case_closed`...) não é erro: a tool respondeu certo, e o banco recusou. O motivo da recusa vai em `assistente.tool.refusal`, também de valores fixos, os do contrato. Separar as duas coisas é o que torna os números úteis: "a tool quebrou" pede uma correção, "o antifraude liberou antes" pede outra coisa.

**Tool desconhecida.** O nome de uma tool que não existe vem do cliente, ou do LLM no passo com autonomia. Ele entra como `_OTHER` em `gen_ai.tool.name` e no nome do span, e o nome recebido fica só no log. Sem isso, cada nome inventado abriria uma série nova.

**O que nunca vai para a telemetria:**

- argumentos e resultado das tools (`gen_ai.tool.call.arguments` e `.result` são opt-in na convenção e ficam desligados), texto de prompt e de resposta do LLM;
- ids de cliente, caso e transação;
- o token.

O gerente (`user.id`, o `sub` do token) entra só no span, para rastrear uma chamada. Ele fica fora das métricas.

**Buckets do histograma.** Os da convenção (de 10 ms a 300 s) mais três abaixo de 10 ms (1, 2 e 5 ms). Os sistemas simulados respondem em milissegundos, e sem esses buckets toda chamada cairia no primeiro e a latência por tool não diria nada.

**Exportação por OTLP, ligada por configuração.** Sem `OTEL_EXPORTER_OTLP_ENDPOINT`, nada é exportado e o middleware grava nos provedores no-op do OpenTelemetry. Testes e CI não mudam.

**Logs.** O `slog` em JSON continua, e cada linha com contexto de trace ganha `trace_id` e `span_id`, para ir do log ao trace. Os erros do próprio OpenTelemetry (coletor fora do ar, endpoint inválido) também saem por ele, em JSON, e não derrubam o servidor.

**Para ver localmente:** a imagem `grafana/otel-lgtm` (coletor OTLP, Prometheus, Tempo e Grafana num container), com um dashboard versionado no repositório e provisionado na subida.

**No agente** (passo seguinte): o exportador ativa os spans que os SDKs já geram (o cliente MCP, que já injeta o `traceparent` em `_meta`, e o SDK da Anthropic, com o conteúdo desligado e fixado em código), mais um span por rodada e por nó do grafo. O feedback útil / não útil do gerente entra como evento no span da rodada.

## Alternativas consideradas

| Alternativa | Por que não |
|---|---|
| Métricas próprias a partir do log (contar linhas) | Funciona para um painel, mas cada consumidor teria de conhecer o nosso formato. Com a convenção, qualquer backend de OpenTelemetry lê as mesmas métricas, e uma ferramenta que entenda MCP já sabe o que elas são |
| Recusa de negócio como erro | Inflaria a taxa de erro com o comportamento correto do servidor. Uma recusa é um resultado previsto no contrato |
| Prometheus direto, sem OpenTelemetry | Só métricas, sem trace entre o agente e o servidor |
| Jaeger para ver os dados | Só traces, sem painéis de taxa e latência por tool |
| Aspire Dashboard | Mostra traces, métricas e logs num container, mas não monta painéis por tool. Bom para depurar, fraco para decidir |
| Trace context pelo cabeçalho HTTP | A convenção define o `_meta` porque um request HTTP pode carregar várias mensagens MCP e uma retentativa repete o HTTP. O cliente MCP em Python já injeta o contexto no `_meta` |

## Consequências

- Dependências novas no servidor: o SDK do OpenTelemetry para Go e os exportadores OTLP por HTTP, e o `logr`, a interface de log que o OpenTelemetry pede para os próprios erros.
- O dashboard depende dos nomes da convenção. Uma versão nova da convenção pede revisar o dashboard junto.
- Os buckets abaixo de 10 ms são um desvio consciente da convenção, registrado aqui.
- Em produção, o coletor seria o do banco, e os mesmos atributos valeriam. Nada sai para um serviço de terceiros.
