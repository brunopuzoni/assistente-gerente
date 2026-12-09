# Escopo

Documento vivo: o que a POC faz, o que ficou de fora de propósito e o que viria depois. Cada item fora do escopo diz o motivo.

## Feito

- **Servidor MCP em Go:** Streamable HTTP sem estado, `/healthz`, logs em JSON e desligamento gracioso ([ADR 0007](adr/0007-stack-do-servidor-mcp.md)).
- **Autenticação do gerente:** JWT Ed25519 validado no servidor (algoritmo fixo, `iss`, `aud`, `exp` de no máximo 1 hora, `sub` e papel), Bearer token obrigatório no `/mcp` e emissor de tokens de desenvolvimento ([ADR 0003](adr/0003-autenticacao-jwt-e-autorizacao-no-servidor.md)). O servidor não sobe sem a chave pública.
- **CI no GitHub Actions:** em todo PR e em todo push no `main`, quatro jobs: o servidor (`gofmt`, `go vet`, `golangci-lint` e testes com o detector de corrida), o agente (ruff, mypy estrito e pytest), o e2e, com o agente contra o servidor Go real, e o build das imagens Docker.
- **Sistemas simulados em SQLite:** migrações embutidas no binário, seed do caso da demo com datas relativas ao relógio e `make db-reset` ([ADR 0004](adr/0004-sqlite-para-os-sistemas-simulados.md)).
- **Contrato das tools** antes do código, com a audiência na estrutura da resposta ([contrato](contrato-das-tools.md), [ADR 0008](adr/0008-audiencia-na-estrutura-da-resposta.md)).
- **Tools de leitura** (`get_handoff`, `get_customer`, `get_payment`, `list_recent_payments`): carteira conferida em toda consulta, seções `for_customer` e `for_manager`, schemas com as restrições do contrato e sem campos nulos (um campo opcional é omitido) e uma linha de log por chamada. Testes provam que nenhum dado restrito sai e que um id de outra carteira responde igual a um inexistente.
- **Tools com efeito** (`cancel_held_payment`, `record_case`): pré-condições na ordem do contrato, cancelamento com `UPDATE ... WHERE status = 'held'`, chave de idempotência gravada na mesma transação do efeito, auditoria append-only garantida por triggers e `make db-release` para simular o antifraude. Testes cobrem cada recusa, a repetição da chave e tentativas concorrentes.
- **Base de conhecimento do gerente** ([ADR 0009](adr/0009-base-de-conhecimento-com-audiencia.md)): um manual fictício com 50 trechos sobre PIX retido, prazos, cancelamento, MED, golpes, orientação de segurança, conduta e sigilo, cada um com audiência `customer`, `manager` ou `restricted`, carregado pelo `make db-reset`. A tool `search_guidance` busca com o BM25 do FTS5, num índice que ignora acentos, e filtra a audiência no `WHERE`, antes do ranking: um trecho restrito nunca disputa uma vaga. A pergunta é tratada como texto, nunca como sintaxe de busca, e um trecho abaixo do score mínimo, ou sem metade dos termos da pergunta, é descartado, com `found: false` quando nenhum passa. Um conjunto rotulado de perguntas mede recall@5, MRR e abstenção no `go test`, com um piso para cada métrica, e o teste de que nada restrito sai passa a cobrir os trechos restritos.
- **Cliente MCP do agente:** respostas em modelos pydantic estritos, com uma classe por audiência, e erros traduzidos. Testado contra um servidor fake e, no e2e, contra o servidor Go.
- **Fluxo do agente no LangGraph** ([fluxo](fluxo-do-agente.md), [ADR 0005](adr/0005-agente-com-langgraph-sem-langchain.md)): uma rodada por fala do gerente, roteamento por intenção em código, pausa para aprovação antes de toda ação com efeito e checkpoint em SQLite, que só reconstrói os tipos do estado. A chave de idempotência nasce com a proposta, e testes provam que a ação roda uma vez ao retomar, ao repetir depois de uma resposta perdida e depois de reiniciar o processo. O diagrama nas docs é gerado do grafo, e um teste falha se os dois divergirem.
- **Verificador de vazamento:** a fala do LLM é barrada se citar um termo da suspeita ou um dado do gerente, e uma fala segura, montada em código, entra no lugar. Inclui um teste de prompt injection pela conversa do app. Uma paráfrase fora da lista passa: o verificador é uma camada entre outras.
- **CLI interativo do gerente:** só um "sim" explícito aprova, a aprovação pendente é perguntada ao reabrir o caso, e uma ação aprovada sem resposta do banco bloqueia rodadas novas até ser repetida com a mesma chave. Recusa subir com o tracing do LangSmith ligado.
- **Tela do gerente (opcional), em Streamlit:** feita porque deu tempo; o CLI continua sendo o caminho principal. Mostra lado a lado o que a cliente já ouviu, a fala sugerida com as citações e o briefing só para o gerente, com a aprovação por botões, o feedback, o encerramento e o trace da última rodada. As regras do atendimento são as mesmas do CLI, num módulo compartilhado (`attendance.py`): a tela não reimplementa nenhuma. Roda só em `127.0.0.1`, e o token fica no processo, nunca no navegador.
- **Etapas de LLM com o Claude** ([ADR 0006](adr/0006-llm-por-etapa-atras-de-interfaces.md)): Haiku 5.5 na classificação da fala do gerente (saída estruturada, intenção restrita ao enum, esforço `low`) e na fala sugerida e no passo com autonomia (esforço `low`, que cortou a fala de 3,6 s para 1,7 s sem perder qualidade na avaliação), com o modelo de cada etapa em configuração. O prompt da fala recebe só as seções `for_customer`, já formatadas como a cliente as leria, e trata a conversa do app e a fala do gerente como dado. Prompts versionados, uma linha de log por chamada sem o texto, timeout curto, e toda falha, recusa ou resposta incompleta vira o aviso de indisponível. Sem chave de API, o atendimento segue só com os fatos. Testes rodam o SDK real contra uma API falsa e conferem que nada do gerente sai na requisição.
- **Passo com autonomia limitada** ([ADR 0005](adr/0005-agente-com-langgraph-sem-langchain.md), [ADR 0006](adr/0006-llm-por-etapa-atras-de-interfaces.md)): uma pergunta clara da cliente fora das intenções fixas vira `open_question`, e o Haiku 5.5 decide se lê os pagamentos recentes dela antes de redigir a fala. O loop de tool use é nosso, com uma tool presa à cliente do caso, no máximo três leituras e só as seções `for_customer` no resultado. O verificador confere a fala também contra o que foi lido. O relato sem pergunta clara continua pedindo reformulação.
- **O agente usa a base de conhecimento** ([ADR 0009](adr/0009-base-de-conhecimento-com-audiencia.md)): nas intenções conhecidas (prazo, situação, terceiro e cancelamento), o nó `fetch_guidance` faz uma consulta fixa, escrita em código e conferida contra o servidor. No passo com autonomia, o `search_guidance` é a segunda tool do modelo, que recebe só os trechos `for_customer`. A fala cita cada trecho que usa com o id entre colchetes, o código tira os marcadores do texto que vai ser dito e o verificador reprova a citação de um trecho que não veio de um `for_customer` desta rodada (um trecho do gerente, um id inventado ou de uma rodada anterior) e o id que sobrar no texto. Os trechos `for_manager` vão para o briefing do gerente, e as falas fixas (terceiro e cancelamento) continuam sem LLM, só com o briefing ao lado. Quando o modelo busca e a base não tem trecho, o gerente é avisado de que a fala não se apoia na base.
- **Resumo do handoff:** na abertura do caso, o Haiku 5.5 resume a conversa da cliente com o app em duas listas curtas, o que ela disse e o que o app já informou, com saída estruturada e esforço `low`. Recebe só a conversa, que a cliente já viu. O gerente lê o resumo no lugar da conversa, e o `/conversa` mostra a conversa inteira. Sem resumo, porque o modelo não respondeu, o CLI mostra a conversa inteira, e o próximo `/fatos` tenta de novo. Um cenário da avaliação confere as duas listas, e o verificador de vazamento confere o resumo em todos.
- **Mudança da transação no meio do atendimento:** quando o antifraude libera a transação entre duas rodadas, o gerente recebe um aviso fixo, montado em código, e a fala sugerida passa a dar a situação de agora em vez de repetir o prazo da análise que a conversa do app citava.
- **Avaliação do agente** ([ADR 0011](adr/0011-avaliacao-do-agente.md), [resultados](avaliacao.md)): `make agent-eval` roda, com o servidor MCP e o Claude de verdade, um conjunto rotulado de 42 falas do gerente no classificador e 13 cenários de ponta a ponta no grafo, com banco novo por cenário e três repetições por item. As asserções são código, sem juiz LLM: intenção, fala do LLM ou fixa, proposta, leituras e buscas, citações, termos que a fala deve ou não ter, e três invariantes (nada muda sem aprovação, nenhum dado do gerente na fala, nenhuma citação inválida). Cada execução grava um JSON com os modelos, as versões dos prompts, latência, tokens e custo, e o relatório é gerado a partir deles. Fica fora da CI, que continua sem LLM.
- **Telemetria do servidor MCP com OpenTelemetry** ([ADR 0010](adr/0010-telemetria-com-opentelemetry.md)): a métrica `mcp.server.operation.duration` e um span por chamada, pela convenção do OpenTelemetry para MCP, com o pai lido do `traceparent` em `_meta`. Erro segue a convenção, e a recusa de negócio fica num atributo próprio, fora da taxa de erro. Nada de argumentos, resultados ou ids de cliente, e o gerente só no span. Os logs ganham `trace_id`. `make obs-up` sobe o Grafana com um dashboard versionado de volume, erro e latência por tool.
- **Telemetria do agente** (ADR 0010): um span por execução do grafo (`invoke_workflow`, pela convenção de GenAI) e por nó, e o trace segue pelo `_meta` até o servidor Go. O SDK da Anthropic gera o span de cada chamada, com o conteúdo desligado e fixado em código. Métricas de latência e tokens por etapa do LLM, com o custo no dashboard. O feedback do gerente (`/util` e `/nao-util`) sai como o evento `gen_ai.evaluation.result`, ligado ao trace da rodada. Testes com exportadores em memória provam que nada do caso vai para a telemetria.
- **Docker Compose:** `make up` sobe o servidor MCP com o banco semeado e o Grafana, e `make docker-agent` abre o atendimento com um token novo. Imagens sem root, a do servidor estática e sem o emissor de tokens, chaves, banco e atendimentos em volumes e nenhum segredo em imagem. A observabilidade é o mesmo `observability/compose.yaml`, incluído no Compose da raiz.

## Planejado para esta entrega

Um atendimento de ponta a ponta: a cliente com um PIX retido, encaminhada do app ao gerente.

- [x] Servidor MCP em Go com os dados fictícios do caso e a classificação por audiência
- [x] Agente em Python com fluxo determinístico em etapas
- [x] Resumo do handoff com o que a cliente disse e o que o app já informou a ela
- [x] Fala sugerida pelo LLM só com dados `cliente`, no tom do banco
- [x] Verificador de vazamento em código sobre a fala sugerida
- [x] Feedback do gerente (útil / não útil) em cada sugestão, registrado na telemetria
- [x] Apoio à decisão de manter ou cancelar a transação retida, com orientação genérica de segurança e sem citar os alertas do destino
- [x] Ações com efeito (cancelar a transação retida, registrar o atendimento) com aprovação do gerente e pré-condições validadas no servidor
- [x] Máquina de estados da transação no servidor (`retida → liberada | cancelada | devolvida`)
- [x] Testes do fluxo com um LLM fake
- [x] Passo com autonomia limitada para perguntas abertas: o LLM escolhe entre as tools de leitura, com limite de chamadas ([ADR 0006](adr/0006-llm-por-etapa-atras-de-interfaces.md))
- [x] Trace por etapa: latência, tokens e custo
- [x] Avaliação por cenários: tools chamadas, bloqueios respeitados, nenhum vazamento
- [x] Conjunto rotulado de falas do gerente para medir a classificação de intenção
- [x] Base de conhecimento do gerente com audiência por trecho e a tool `search_guidance` (BM25 no SQLite, filtro de audiência antes do ranking, abstenção)
- [x] Avaliação da recuperação na CI: recall@k, MRR e abstenção num conjunto rotulado de perguntas
- [x] Citações na fala sugerida, conferidas em código contra os trechos `cliente` recuperados
- [x] Máscara dos dados pessoais de formato reconhecível na conversa da cliente com o app, no servidor, antes do LLM ([ADR 0012](adr/0012-mascara-de-dados-pessoais-na-conversa.md))

## Fora do escopo (e por quê)

| Item | Motivo |
|---|---|
| Segundo roteiro: a conta da cliente bloqueada de forma preventiva | É um caso legítimo de gerente, mas um segundo roteiro dobraria o escopo. É a primeira evolução. A profundidade desta entrega vem da decisão de manter ou cancelar |
| Acompanhar a conversa ao vivo (golpe em andamento) | Pede streaming de transcrição e outro fluxo. Fica como evolução, reaproveitando as tools |
| Fila proativa da carteira | Não é "um atendimento", e o case pede o atendimento de um gerente com um cliente |
| Cliente PJ | Mais entidades e regras sem reforçar a ideia central |
| Integração real com o app ou com sistemas do banco | A POC usa dados fictícios. O handoff é simulado |
| Regras reais de antifraude e de retenção | São fictícias e inspiradas no PIX, sem descrever nenhuma instituição |
| Login na tela do gerente | A tela usa o gerente do token de desenvolvimento e roda só na máquina local. Em produção, a identidade viria do SSO do banco, e o token do MCP seria o do gerente autenticado ([ADR 0003](adr/0003-autenticacao-jwt-e-autorizacao-no-servidor.md)) |
| Tela no celular | O gerente atende na estação de trabalho, e a tela mostra três colunas lado a lado, que é a ideia central. Uma versão compacta não acrescenta nada à POC |

## Ideias futuras

- **Golpe em andamento:** a cliente está prestes a pagar um golpista, e o agente acompanha a conversa e sugere perguntas e um protocolo.
- **Fila proativa:** "três clientes da sua carteira têm pagamentos retidos; ligue antes que eles liguem".
- **Conta bloqueada (primeira evolução):** a cliente teve a própria conta bloqueada de forma preventiva depois de pagar um destino suspeito. O app não informa o motivo e encaminha o desbloqueio ao gerente. O gerente verifica a identidade, confirma que ela reconhece o pagamento, descarta coação e solicita o desbloqueio.
- **Cliente que recebeu de uma origem suspeita** e teve a própria conta bloqueada de forma cautelar.
- **Modelo de decisão na classificação:** o Clef-flash como segunda implementação do classificador de intenção, medido no mesmo conjunto rotulado. As probabilidades que ele devolve permitiriam exigir uma confiança mínima antes de seguir ([ADR 0006](adr/0006-llm-por-etapa-atras-de-interfaces.md)).
- **Busca híbrida:** BM25 combinado com embeddings, comparado no mesmo conjunto rotulado da recuperação. Só substitui o BM25 se ganhar ([ADR 0009](adr/0009-base-de-conhecimento-com-audiencia.md)).
