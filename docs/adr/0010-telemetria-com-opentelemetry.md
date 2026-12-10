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

**Para ver localmente:** a imagem `grafana/otel-lgtm` (coletor OTLP, Prometheus, Tempo, Loki e Grafana num container), com os dashboards versionados no repositório e provisionados na subida.

**No agente**, com a mesma ligação por `OTEL_EXPORTER_OTLP_ENDPOINT` e a mesma regra de conteúdo (nada do caso, nem o `case_id`):

- **Span por execução do grafo:** `invoke_workflow assistente-gerente`, o nome que a convenção de GenAI dá ao fluxo definido pela aplicação, como um `StateGraph` do LangGraph. Uma execução, e não uma fala do gerente: o tempo que ele leva para aprovar não entra na latência. A pausa para aprovação não é erro.
- **Span por nó do grafo** (`node classify`, `node act`...). A convenção não define este nível; o nome do nó vai em `assistente.graph.node`.
- **Os spans dos SDKs:** o cliente MCP abre um span por chamada e injeta o `traceparent` no `_meta`, e o trace segue até o servidor Go. O SDK da Anthropic abre um span por chamada à API, com o conteúdo fixado em desligado em código (a opção no código faz o SDK ignorar `ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE`) e sem propagação, porque o `traceparent` só serviria ao tracing do lado da Anthropic, que a POC não usa.
- **Métricas do LLM, com os nomes da convenção:** `gen_ai.client.inference.duration` e os contadores `gen_ai.client.inference.usage.input_tokens` e `.output_tokens`, com a etapa (`assistente.llm.stage`) e a versão do prompt. O custo é calculado no dashboard, com o preço de tabela do modelo.
- **Feedback do gerente** (`/util` e `/nao-util` no CLI): o evento `gen_ai.evaluation.result` da convenção, ligado ao span da rodada que sugeriu a fala. O span já terminou quando o gerente avalia, então o evento sai como log do OpenTelemetry com o contexto dele, e não como evento no span. Um contador (`assistente.suggestion.feedback`) alimenta o dashboard.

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
- **O primeiro valor de uma série não entra num `increase()`.** O `increase()` precisa de duas leituras, e uma série nasce já com o valor da primeira exportação. Com o volume da demo, são justamente os eventos raros que somem: uma recusa, um erro, o primeiro encerramento, cada sessão do CLI (`service.instance.id`) e cada versão nova do servidor. As flags do Prometheus para o início do contador (`created-timestamp-zero-ingestion`, `use-start-timestamps`) foram testadas e só ajudam quando o processo subiu dentro da janela do painel. Os dois dashboards contam cada série assim:
  - se ela já existia no começo da janela, pelo `increase()`;
  - se nasceu dentro da janela, pelo `increase()` mais a primeira leitura (`min_over_time`);
  - se só tem uma leitura, pelo valor dela.

  Conferido contra as amostras brutas: o total de chamadas bateu por tool. Os gráficos ao longo do tempo usam a mesma conta em janelas que olham para frente (`offset` negativo): o Grafana alinha o fim da consulta ao passo e cortaria a última barra, que na demo é a do atendimento em curso.
- Com o `.env` da demo, o servidor descartável do `make agent-e2e` também exporta, e de propósito: os testes geram volume e os desfechos que um atendimento raramente causa, como as recusas e os erros. As séries dele saem com `service_version="dev"`, porque o binário é compilado sem a versão, e o `make mcp-run` grava o commit. Um filtro por esse rótulo separa um tráfego do outro.
- Em produção, o coletor seria o do banco, e os mesmos atributos valeriam. Nada sai para um serviço de terceiros.
