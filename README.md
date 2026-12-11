# Assistente do Gerente

Prova de conceito de um agente de IA que apoia o **gerente** de um banco fictício durante o atendimento a um cliente. O agente prepara o gerente para conversas em que o humano faz diferença: entrega o contexto, os fatos do sistema, o que pode e o que não pode ser dito, e uma sugestão de fala. Quem conversa com o cliente e decide é sempre o gerente.

> Case técnico. Todos os dados são fictícios.

## O problema

O cliente tem dois caminhos: o assistente de IA do app, que atende sozinho, ou o gerente, uma pessoa. Muitas dúvidas se resolvem no app. Algumas não, e são essas que chegam ao gerente:

- **a resposta depende de informação que o app não pode dar** ao cliente;
- **há urgência e medo**, e o cliente quer falar com alguém de confiança;
- **é preciso julgamento humano** sobre o próximo passo.

O primeiro cenário da POC junta os três. A cliente fez um PIX para um prestador de serviço e a transação ficou **retida por suspeita na conta de destino**. No app, ela só consegue ouvir que a transação está "em análise". Ela pede para falar com o gerente e chega com perguntas difíceis: *"Perdi o dinheiro? Minha conta vai ser bloqueada? Esse prestador é golpista?"*

O gerente precisa tranquilizá-la **com fatos**, sem revelar dados de terceiros (sigilo bancário) e sem dizer nada que avise um possível investigado. Em seguida vem a pergunta mais difícil: *"Então, devo cancelar?"*. O gerente sabe mais do que pode dizer, e quem decide é a cliente. O agente existe para que ele conduza essa conversa bem e rápido.

## A ideia central: o mesmo fato, audiências diferentes

Cada dado que o servidor MCP devolve vem classificado pela audiência que pode vê-lo:

| Classificação | Quem vê | Exemplo |
|---|---|---|
| `cliente` | cliente e gerente | "A transação está retida para análise; a sua conta não tem restrição" |
| `gerente` | só o gerente, para entender o caso | "A conta de destino tem alertas de fraude" |
| `restrito` | ninguém no atendimento | "3 contestações por golpe contra a conta de destino nos últimos 7 dias" |

O agente usa tudo o que o gerente pode ver para montar o contexto, mas redige a fala sugerida **só com dados `cliente`**. Um verificador em código confere que nada de fora vazou. Essa regra não depende do LLM obedecer a um prompt.

## Arquitetura

- **Servidor MCP em Go** (`mcp-server/`): os "sistemas do banco" em SQLite, com dados fictícios. Expõe as tools de leitura, com a audiência na estrutura da resposta e a carteira do gerente dentro da query, a fila da carteira (`list_cases`), a busca na base de conhecimento do gerente (`search_guidance`), com a audiência filtrada por trecho, e as tools com efeito (`cancel_held_payment`, `record_case`), com pré-condições, idempotência e auditoria. A conversa da cliente com o app sai com os dados pessoais mascarados, antes de chegar ao LLM ([ADR 0012](docs/adr/0012-mascara-de-dados-pessoais-na-conversa.md)). O [contrato das tools](docs/contrato-das-tools.md) descreve cada uma.
- **Agente em Python** (`agent/`): um fluxo determinístico em etapas no LangGraph, com duas interfaces para o gerente: um CLI interativo e uma tela em Streamlit. O código escolhe o roteiro, monta os fatos, aplica os bloqueios, pede a aprovação e verifica a saída. O LLM (Claude Haiku 5.5, [ADR 0006](docs/adr/0006-llm-por-etapa-atras-de-interfaces.md)) interpreta a fala do gerente, resume a conversa da cliente com o app e redige a fala sugerida. Para uma pergunta fora do roteiro, um passo com autonomia limitada escolhe o que ler, com tools presas à cliente do caso e no máximo três leituras ([ADR 0005](docs/adr/0005-agente-com-langgraph-sem-langchain.md)). A fala cita os trechos da base de conhecimento, e o verificador confere cada citação ([ADR 0009](docs/adr/0009-base-de-conhecimento-com-audiencia.md)).
- **Gerente no controle, servidor como última barreira:** toda ação com efeito exige a aprovação explícita do gerente no agente. O servidor ainda valida as pré-condições por conta própria: caso aberto, titularidade, alçada e a transação ainda retida no instante da escrita.
- **Telemetria:** traces e métricas por OpenTelemetry, da fala do gerente à tool no servidor, sem o conteúdo do atendimento nem ids de cliente ([ADR 0010](docs/adr/0010-telemetria-com-opentelemetry.md)).

```mermaid
flowchart LR
    G([Gerente]) --> I["CLI ou tela em Streamlit"]
    subgraph agente["Agente em Python"]
        I --> F["Fluxo no LangGraph<br/>roteiro, aprovação e verificador"]
        F --> C[("Checkpoint<br/>do atendimento")]
    end
    subgraph servidor["Servidor MCP em Go"]
        T["Tools com audiência<br/>e carteira na query"] --> D[("SQLite: sistemas do banco<br/>e base de conhecimento")]
    end
    L["Claude Haiku 5.5"]
    O["Grafana<br/>Prometheus e Tempo"]
    F -- "só dados da audiência cliente" --> L
    F -- "MCP com o JWT do gerente" --> T
    F -. OpenTelemetry .-> O
    T -. OpenTelemetry .-> O
```

As decisões estão nos [ADRs](docs/adr/), e o grafo do agente, nó a nó, no [fluxo do agente](docs/fluxo-do-agente.md).

## Resultados

A [avaliação do agente](docs/avaliacao.md) chama o servidor MCP e o Claude de verdade. Na execução de 09/12, com o Haiku 5.5 e três repetições por item:

| O que | Resultado |
|---|---|
| Classificação, falas de ajuste | 126/126 |
| Classificação, falas escritas depois do ajuste, que nunca guiaram o prompt | 57/57 |
| Cenários do grafo inteiro, com as três invariantes (nada sem aprovação, nenhum dado do gerente na fala, nenhuma citação inválida) | 39/39 |
| Rodada (média / p95) | 2,8 s / 6,2 s |
| Custo da execução inteira | US$ 0,05 |

O Sonnet 5.5 teve a mesma qualidade, com 17 vezes o custo ([ADR 0006](docs/adr/0006-llm-por-etapa-atras-de-interfaces.md)). A busca na base de conhecimento tem a própria avaliação, que roda na CI: num conjunto de 57 perguntas rotuladas, recall@5 de 0,894, MRR de 0,858 e abstenção em 15 de 16 perguntas que a base não cobre ([`guidance_eval_test.go`](mcp-server/internal/store/guidance_eval_test.go)).

## Por onde ler o código

1. [Contrato das tools](docs/contrato-das-tools.md): o que o servidor aceita e devolve, com a audiência de cada campo.
2. [`mcp-server/internal/auth/`](mcp-server/internal/auth/): o JWT do gerente, validado em cada chamada.
3. [`mcp-server/internal/tools/`](mcp-server/internal/tools/): as tools, com a resposta montada por audiência.
4. [`mcp-server/internal/store/`](mcp-server/internal/store/): a carteira dentro da query e, no [`effect.go`](mcp-server/internal/store/effect.go), as pré-condições, a idempotência e a auditoria numa transação só.
5. [`agent/src/assistant/graph.py`](agent/src/assistant/graph.py) e [`nodes.py`](agent/src/assistant/nodes.py): o fluxo, uma rodada por fala e a pausa só na aprovação.
6. [`agent/src/assistant/verify.py`](agent/src/assistant/verify.py): o verificador da fala sugerida.
7. [`agent/src/assistant/attendance.py`](agent/src/assistant/attendance.py): as regras do atendimento que o CLI e a tela compartilham.
8. [`agent/evaluation/`](agent/evaluation/): as falas rotuladas, os cenários e as asserções da avaliação.

## Como rodar

Requer Go 1.27, Python 3.15 e o [uv](https://docs.astral.sh/uv/) para o agente (o uv baixa o Python, se faltar) e, para o `make mcp-lint`, o [golangci-lint](https://golangci-lint.run) v2.15. A telemetria e o Compose pedem o Docker com o Compose v2. Rode `make` para ver todos os alvos.

```bash
cp .env.example .env              # uma vez: a chave da Anthropic e o coletor OTLP, se for usar
make dev-keys                     # par de chaves Ed25519 em .dev/ (uma vez)
make db-reset                     # banco SQLite em .dev/ com os casos da demo e a base de conhecimento
make mcp-run                      # servidor MCP em http://localhost:8080/mcp
export MCP_TOKEN=$(make dev-token SUB=G001)
make agent-run                    # abre o caso case_01 no agente
make db-release                   # simula o antifraude liberando o PIX retido
```

O `make` carrega o `.env` em todos os alvos, e uma variável exportada no shell vence a do arquivo. Sem `ANTHROPIC_API_KEY`, o agente segue só com os fatos.

O agente é uma conversa no terminal: cada frase digitada é o que a cliente perguntou ou pediu, e `/ajuda` lista os comandos. Uma ação com efeito só roda depois de o gerente digitar `sim`. Cada atendimento fica salvo em `.dev/atendimentos.sqlite` (ou em `AGENT_STATE_DB`): sair e abrir o mesmo caso continua de onde parou.

O seed traz três casos na carteira do G001: `case_01` e `case_04`, com alertas na conta de destino, e `case_03`, uma análise de rotina para mostrar o antifraude liberando o PIX no meio do atendimento (`make db-release PAY=pay_05`). O `case_02` é de outra carteira, a do G002: com o token do G001 ele não existe, e com `SUB=G002` são os casos do G001 que não existem. O `/casos` lista a fila, e o `/caso case_03` troca de atendimento sem sair do CLI nem recriar o banco; o caso anterior fica salvo. Encerrar um caso não fecha o CLI: dá para abrir o próximo na hora. Depois de um cancelamento, o `/encerrar` já sugere o desfecho "pagamento cancelado" (Enter aceita), e um caso encerrado na tela aparece encerrado no CLI, e vice-versa. O agente se recusa a subir com o tracing do LangSmith ligado (`LANGSMITH_TRACING` ou `LANGCHAIN_TRACING_V2`), que enviaria os dados do atendimento para fora.

### Tela do gerente

O mesmo atendimento numa página, com o que a cliente já ouviu, a fala sugerida e o que é só para o gerente lado a lado:

```bash
make mcp-run                      # em outro terminal, como para o CLI
export MCP_TOKEN=$(make dev-token SUB=G001)
make ui                           # http://127.0.0.1:8501, com o caso case_01 (ou CASE=)
```

A tela segue as mesmas regras do CLI e usa o mesmo checkpoint: um caso aberto no CLI continua na tela, e vice-versa. A barra lateral mostra a fila da carteira, e escolher outro caso troca de atendimento sem fechar o anterior. A aprovação é por botões, e enquanto há uma proposta ou uma ação caída a fala fica bloqueada. Ela só escuta em `127.0.0.1`, e o token fica no processo, nunca no navegador. O Streamlit fica num grupo de dependências à parte (`ui`): a imagem Docker do agente não o instala. A primeira página demora alguns segundos, o tempo de importar o agente.

No WSL2, o navegador do Windows abre a primeira página pelo `127.0.0.1`, mas perde o websocket ao recarregar ou abrir outra aba, e a tela fica em branco. É o repasse do `localhost` do WSL: um app Streamlit de uma linha tem o mesmo problema. Use o IP do WSL, que só a própria máquina alcança:

```bash
make ui UI_ADDRESS=$(hostname -I | awk '{print $1}')   # abra http://<esse IP>:8501
```

O `/mcp` exige `Authorization: Bearer $MCP_TOKEN`. O token vale 1 hora, o máximo que o servidor aceita, e é emitido pelo `devtoken`, um emissor **só para desenvolvimento** que faz o papel do provedor de identidade ([ADR 0003](docs/adr/0003-autenticacao-jwt-e-autorizacao-no-servidor.md)).

### Com Docker

Só com Docker e o Compose v2, sem Go nem uv na máquina:

```bash
make up                           # servidor MCP em http://localhost:8080/mcp e Grafana em http://localhost:3000
make docker-agent                 # abre o caso case_01 no agente, com um token novo de G001
make docker-agent-build           # o mesmo, reconstruindo antes a imagem do agente
make docker-db-release            # simula o antifraude liberando o PIX retido
make down                         # derruba tudo; chaves, banco e atendimentos ficam nos volumes
```

Na primeira subida, o Compose gera o par de chaves e semeia o banco, cada um num volume. As chaves não entram em nenhuma imagem, e a do servidor não carrega o emissor de tokens, que fica numa imagem à parte (`devtools`). O servidor e o agente rodam sem root e exportam a telemetria para o Grafana do próprio Compose.

O `make docker-agent` usa a imagem que já existe e só a constrói na primeira vez, então sair e reabrir o caso é rápido. Depois de mudar o código do agente, use o `make docker-agent-build`. Os dois aceitam `CASE=` e `SUB=` e leem `ANTHROPIC_API_KEY` do ambiente ou do `.env`. Sem o `make`, o mesmo atendimento abre com:

```bash
export MCP_TOKEN=$(docker compose run --rm -T devtools devtoken token -key /keys/jwt.key -sub G001)
docker compose run --rm agent case_01
```

`make docker-db-reset` recria o banco com os casos da demo e zera os atendimentos, e `make docker-clean` apaga os volumes. O `make up` ocupa as portas 8080, 3000, 4317 e 4318: pare antes o `make mcp-run`, se estiver rodando.

A tela do gerente não está na imagem do agente. Com o Compose, ela roda no host, com o uv, contra o servidor do Compose, que escuta no mesmo endereço do `make mcp-run`:

```bash
make up
export MCP_TOKEN=$(make docker-token)
make ui
```

O checkpoint da tela fica no `.dev/` do host, separado do volume do agente no Compose: um caso aberto no `make docker-agent` não continua na tela.

### Telemetria

O servidor e o agente exportam traces e métricas por OpenTelemetry quando `OTEL_EXPORTER_OTLP_ENDPOINT` está definido ([ADR 0010](docs/adr/0010-telemetria-com-opentelemetry.md)). Sem ela, nada é exportado. Para ver localmente, com Docker:

```bash
make obs-up                       # Grafana em http://localhost:3000 e coletor OTLP na porta 4318
make mcp-run                      # com OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 descomentada no .env
make agent-run                    # o mesmo .env liga a telemetria do agente
```

Na pasta "Assistente do gerente" do Grafana há dois dashboards. "Servidor MCP: tools" mostra o volume, a taxa de erro, a latência e as recusas do banco por tool. "Agente: rodadas e LLM" mostra a latência das rodadas e de cada nó do grafo, a latência, os tokens e o custo de cada etapa de LLM e as avaliações do gerente. Um trace vai da fala do gerente às tools no servidor, e a tela mostra o link do trace da última rodada. No CLI, `/util` e `/nao-util` avaliam a última fala sugerida. `make obs-down` derruba o container.

O container guarda as métricas, os traces e os logs dentro dele, sem volume. Para levá-los a outro computador:

```bash
make o11y-export                  # neste computador, com o LGTM de pé: salva tudo em o11y.tgz
make o11y-import                  # no outro, com o o11y.tgz na raiz: recria o LGTM com esses dados
```

O import apaga os dados que o LGTM de lá já tinha. Os dashboards abrem na última meia hora: escolha um período que cubra a data dos dados.

### Avaliação do agente

```bash
make agent-eval                                      # falas rotuladas e cenários, com o Claude de verdade
make agent-eval ARGS="--repetitions 1 --only prazo"  # uma rodada de um cenário
REPLY_MODEL=claude-sonnet-5-5 make agent-eval        # outro modelo na fala
```

Precisa da `ANTHROPIC_API_KEY` no `.env` e custa alguns centavos de dólar com o Haiku. O comando sobe um servidor MCP descartável, com um banco novo por cenário, e regenera o [relatório da avaliação](docs/avaliacao.md) ([ADR 0011](docs/adr/0011-avaliacao-do-agente.md)). Não roda na CI.

A CI roda em todo PR quatro jobs: o servidor (`make mcp-lint` e `make mcp-test`), o agente (`make agent-lint` e `make agent-test`), o e2e (`make agent-e2e`), que sobe o servidor Go com o seed e roda o agente contra ele, e o build das imagens Docker.

## Documentação

- [Decisões de arquitetura (ADRs)](docs/adr/)
- [Contrato das tools: entrada, saída, pré-condições e erros](docs/contrato-das-tools.md)
- [Fluxo do agente: o grafo, os nós e as garantias](docs/fluxo-do-agente.md)
- [Avaliação do agente: os números de cada execução](docs/avaliacao.md)
- [Escopo: o que foi feito, o que ficou de fora e ideias futuras](docs/escopo.md)
- [Uso de IA no desenvolvimento](docs/uso-de-ia.md)
