# Contrato das tools do servidor MCP

O que o servidor expõe ao agente: a entrada e a saída exatas de cada tool, as regras que ela aplica e os resultados possíveis. Vale antes do código. As structs Go seguem este contrato, e o `inputSchema` e o `outputSchema` publicados são derivados delas ([ADR 0007](adr/0007-stack-do-servidor-mcp.md)).

## Regras que valem para todas

- **Identidade:** toda tool lê o gerente do token (`sub`). Não existe parâmetro de gerente.
- **Carteira:** um caso, cliente ou transação fora da carteira recebe a mesma resposta de um inexistente ([ADR 0003](adr/0003-autenticacao-jwt-e-autorizacao-no-servidor.md)). A carteira é conferida antes de qualquer outra regra, para que nenhum resultado revele a existência de um dado de outra carteira.
- **Audiência na estrutura da resposta** ([ADR 0001](adr/0001-tema-pix-retido-e-audiencias.md), [ADR 0008](adr/0008-audiencia-na-estrutura-da-resposta.md)). Todo recurso devolvido por uma tool de leitura tem três partes:
  - `id`: o identificador opaco do recurso, sem informação de negócio, tratado como `gerente`. É o que o agente usa para encadear chamadas;
  - `for_customer`: o que pode ser dito à cliente (audiência `cliente`);
  - `for_manager`: o que só o gerente vê (audiência `gerente`).

  Não há seção para `restrito`: as structs de saída não têm onde colocar esse dado, então ele não sai do servidor por construção. Um campo novo precisa entrar numa das duas seções, ou seja, não existe dado de negócio sem classificação na resposta. O `for_manager` só é montado para o papel `gerente`, o único aceito hoje.
- **O mesmo fato, audiências diferentes.** Um fato pode aparecer nas duas seções com redações diferentes. O status da transação é "Em análise" em `for_customer` e `held`, com o motivo da retenção, em `for_manager`. O detalhe dos alertas é `restrito` e fica no banco.
- **Uso no agente:** a fala sugerida é redigida só com as seções `for_customer`. As seções `for_manager` vão para o briefing e são a referência do verificador de vazamento.
- **Resultado de negócio não é erro.** "A transação já foi liberada" volta como resultado estruturado, com o estado atual. Erro da tool (`isError`) fica para entrada inválida, recurso não encontrado e falha de verdade.
- **Nomes** de tools, campos e valores de enum em inglês, como os identificadores do código. Descrições das tools, `instructions` do servidor e textos em português.
- **`instructions` do servidor:** explicam as duas seções e que `for_manager` nunca vai para a cliente. As descrições das tools repetem essa regra, porque nem todo cliente repassa as `instructions` ao modelo.

## Tipos comuns

| Tipo | Formato | Exemplo |
|---|---|---|
| `CaseID`, `CustomerID`, `PaymentID`, `PassageID` | string com prefixo `case_`, `cus_`, `pay_` e `gdn_`, seguido de 1 a 32 letras ou dígitos | `"pay_01"` |
| `IdempotencyKey` | UUID em texto. O agente gera sempre a versão 4 (aleatória): a chave só precisa ser única, e nada depende da ordem em que as chaves nascem | `"7f9c2b1e-5d4a-4c3e-9b8f-1a2b3c4d5e6f"` |
| `DateTime` | RFC 3339, com fuso | `"2026-12-05T14:00:00-03:00"` |
| `Date` | `AAAA-MM-DD` | `"2014-03-10"` |
| `Cents` | inteiro ≥ 0, valor em centavos, sem ponto flutuante | `350000` (R$ 3.500,00) |
| `PaymentStatus` | `held` (retida), `released` (liberada), `cancelled` (cancelada), `returned` (devolvida) | `"held"` |

Todos os campos são obrigatórios, salvo quando a tabela diz "opcional". Um campo opcional ausente é omitido, nunca enviado como `null`.

As restrições (prefixo, tamanho, faixa, enum) entram no schema publicado. A inferência das structs dá só o tipo, a obrigatoriedade e a descrição, e as restrições são acrescentadas ao schema inferido. Assim, o SDK rejeita a entrada inválida antes do handler e também confere a saída: o servidor não consegue devolver um status fora do enum.

## Tools de leitura

Annotations: `readOnlyHint: true`, `openWorldHint: false`. Ficam disponíveis no passo com autonomia limitada ([ADR 0005](adr/0005-agente-com-langgraph-sem-langchain.md)), menos o `list_cases`, que é das interfaces do gerente e não entra no atendimento.

### `get_handoff`

O caso encaminhado pelo app: a conversa da cliente com o app e os ids para seguir.

**De onde vem o caso.** Quando a cliente pede o gerente, o app abre um caso no sistema de atendimento, com a conversa anexada. O `case_id` nasce aí, antes do agente. O caso entra na fila do gerente (`list_cases`), e o agente começa quando o gerente abre o caso: o `case_id` é passado na partida do agente (argumento do CLI, `/caso` no CLI ou a fila na tela), e o agente o adota como `thread_id`. Abrir o mesmo caso de novo retoma o mesmo checkpoint.

Na POC, o sistema de atendimento é simulado no SQLite do servidor (os casos e as mensagens de cada caso). O seed cria três casos com ids fixos na carteira do G001, com conversas fictícias e horários relativos ao `Clock`: `case_01` (Helena, alertas na conta de destino), `case_03` (Marina, análise de rotina, sem alertas, que o antifraude pode liberar no meio do atendimento) e `case_04` (Beatriz, alertas na conta de destino). O `case_02` é do G002, para os testes de carteira. Em produção, a tool chamaria a API do sistema de casos, atrás da mesma interface do `store` ([ADR 0004](adr/0004-sqlite-para-os-sistemas-simulados.md)).

**Entrada**

| Campo | Tipo |
|---|---|
| `case_id` | `CaseID` |

**Saída**

| Campo | Tipo | Descrição |
|---|---|---|
| `id` | `CaseID` | |
| `for_customer.messages` | lista, em ordem cronológica | a conversa com o app |
| `for_customer.messages[].author` | `customer` ou `app` | quem escreveu |
| `for_customer.messages[].sent_at` | `DateTime` | |
| `for_customer.messages[].text` | string | com os dados pessoais de formato reconhecível trocados por marcadores, como `[CPF]` e `[CÓDIGO]` |
| `for_manager.status` | `open` ou `closed` | |
| `for_manager.opened_at` | `DateTime` | quando o app encaminhou o caso |
| `for_manager.customer_id` | `CustomerID` | |
| `for_manager.payment_id` | `PaymentID` | a transação que motivou o caso |

A conversa é audiência `cliente` porque a cliente escreveu ou leu cada mensagem. Ela é texto da cliente e entra no prompt como dado, delimitado, nunca como instrução: é o vetor de prompt injection do cenário e vira caso de teste do verificador.

Como é texto livre, a conversa pode trazer o que a classificação não cobre: o CPF, o cartão ou o código que um golpista pediu. O servidor mascara esses dados antes de devolvê-la, porque ela vai ao LLM ([ADR 0012](adr/0012-mascara-de-dados-pessoais-na-conversa.md)).

### `list_cases`

A fila do gerente: os casos encaminhados pelo app à carteira dele, para escolher qual abrir. É das interfaces do gerente (a barra lateral da tela e o `/casos` do CLI). O fluxo do agente não a chama, e ela não entra no passo com autonomia: num atendimento, o `case_id` já vem na partida.

Não é a fila proativa da carteira (o agente sugerindo quem procurar), que continua fora do escopo: só lista o que o app já encaminhou.

**Entrada:** nenhuma. O gerente vem do token.

**Saída**

| Campo | Tipo | Descrição |
|---|---|---|
| `cases` | lista | do caso encaminhado há mais tempo para o mais recente, até 50 |
| `cases[].id` | `CaseID` | |
| `cases[].for_manager.status` | `open` ou `closed` | |
| `cases[].for_manager.opened_at` | `DateTime` | quando o app encaminhou o caso |
| `cases[].for_manager.customer_name` | string | |
| `cases[].for_manager.amount_cents` | `Cents` | valor da transação que motivou o caso |

É o único recurso sem `for_customer`: a fila é uma tela do gerente, e nada dela vai à cliente. O nome e o valor também aparecem em `for_customer` no `get_customer` e no `get_payment`, porque a cliente pode ouvi-los no atendimento dela; aqui, numa lista com outras clientes, são só do gerente. Os casos encerrados continuam na lista, no mesmo lugar, para a ordem não mudar quando o gerente encerra um caso. O teto de 50 é de uma tela de escolha, não de uma busca na carteira: uma fila maior pediria filtro (só abertos, período), não paginação.

### `get_customer`

**Entrada:** `customer_id` (`CustomerID`).

**Saída**

| Campo | Tipo | Descrição |
|---|---|---|
| `id` | `CustomerID` | |
| `for_customer.name` | string | nome completo |
| `for_customer.account_status` | `active` ou `blocked` | situação da conta |
| `for_manager.segment` | string | segmento de relacionamento |
| `for_manager.customer_since` | `Date` | |

### `get_payment`

**Entrada:** `payment_id` (`PaymentID`).

**Saída**

| Campo | Tipo | Descrição |
|---|---|---|
| `id` | `PaymentID` | |
| `for_customer.amount_cents` | `Cents` | |
| `for_customer.recipient_name` | string | o recebedor como apareceu à cliente no comprovante |
| `for_customer.paid_at` | `DateTime` | quando a cliente fez o PIX |
| `for_customer.status_label` | string | o status na redação para a cliente (tabela abaixo) |
| `for_customer.review_deadline` | `DateTime`, opcional | prazo da análise. Só com `status` = `held` |
| `for_manager.status` | `PaymentStatus` | |
| `for_manager.hold_reason` | string, opcional | motivo da retenção, na redação para o gerente. Só com `status` = `held` |

O servidor traduz o status para a cliente. O agente não redige essa tradução:

| `status` | `status_label` |
|---|---|
| `held` | Em análise |
| `released` | Concluída |
| `cancelled` | Cancelada |
| `returned` | Devolvida |

**O restrito é a fonte, não o destino.** Os alertas da conta de destino (por exemplo, conta aberta há poucos dias, contestações recentes) e a comunicação de operação suspeita são `restrito` e ficam no servidor. O servidor deriva deles, em código, o que cada audiência vê: o `hold_reason` diz ao gerente que há alertas no destino, sem dizer quais, e o `status_label` diz à cliente que a transação está em análise. O gerente sabe que há risco, o que basta para orientar com cuidado, e não conhece o detalhe que não pode deixar escapar ([ADR 0001](adr/0001-tema-pix-retido-e-audiencias.md)).

Exemplo:

```json
{
  "id": "pay_01",
  "for_customer": {
    "amount_cents": 350000,
    "recipient_name": "Reformas Silva",
    "paid_at": "2026-12-05T14:00:00-03:00",
    "status_label": "Em análise",
    "review_deadline": "2026-12-08T14:00:00-03:00"
  },
  "for_manager": {
    "status": "held",
    "hold_reason": "Alertas registrados na conta de destino"
  }
}
```

### `list_recent_payments`

As transações mais recentes da cliente, para perguntas sobre a conta.

**Entrada**

| Campo | Tipo |
|---|---|
| `customer_id` | `CustomerID` |
| `limit` | inteiro de 1 a 10, opcional, padrão 5 |

**Saída**

| Campo | Tipo | Descrição |
|---|---|---|
| `customer_id` | `CustomerID` | |
| `payments` | lista da saída de `get_payment` | da mais recente para a mais antiga, pelo `paid_at` |

### `search_guidance`

Busca na base de conhecimento do gerente: regras do PIX e do MED, prazos, golpes comuns, orientação de segurança e sigilo ([ADR 0009](adr/0009-base-de-conhecimento-com-audiencia.md)).

**Entrada**

| Campo | Tipo |
|---|---|
| `query` | string de 3 a 300 caracteres, em linguagem natural |
| `limit` | inteiro de 1 a 8, opcional, padrão 5. Total de trechos somando as duas seções |

**Regras**

- **Audiência por trecho.** Cada trecho da base tem audiência `customer`, `manager` ou `restricted`. A consulta filtra a audiência no `WHERE`, junto com a busca, antes de ordenar e cortar. Um trecho `restricted` nunca é devolvido e nunca ocupa uma vaga do `limit`.
- **Ranking:** BM25 do FTS5, com um tokenizador que ignora acentos. O `rank` é a posição no ranking único das duas seções (1 é o mais relevante).
- **A consulta é texto, não sintaxe.** O servidor separa os termos, descarta as palavras vazias do português e monta a expressão do FTS5. Aspas, operadores e parênteses na `query` não alteram nem quebram a busca.
- **Abstenção.** Um trecho abaixo do score mínimo, ou com menos da metade dos termos da pergunta, é descartado. O score mínimo é configuração do servidor, calibrada no conjunto rotulado. Sem nenhum trecho, `found` é `false` e as listas vêm vazias. Não encontrar é um resultado, não um erro.
- **Sem carteira.** O conhecimento não pertence a uma cliente, então não há conferência de carteira. O token e o papel `gerente` continuam obrigatórios.
- **A `query` entra no log só pelo tamanho**, porque o gerente pode escrever dados da cliente nela.

**Saída**

| Campo | Tipo | Descrição |
|---|---|---|
| `found` | booleano | `false` quando nenhum trecho passou do score mínimo e da cobertura mínima |
| `for_customer.passages` | lista, ordenada pelo `rank` | trechos que podem ser ditos à cliente |
| `for_manager.passages` | lista, ordenada pelo `rank` | trechos só para o gerente |
| `…passages[].id` | `PassageID` | o que a fala cita |
| `…passages[].title` | string | |
| `…passages[].text` | string | |
| `…passages[].rank` | inteiro ≥ 1 | posição no ranking único |

Exemplo:

```json
{
  "found": true,
  "for_customer": {
    "passages": [
      {
        "id": "gdn_med01",
        "title": "Devolução pelo MED",
        "text": "Quem foi vítima de golpe pode pedir a devolução de um PIX pelo app em até 80 dias. Quanto antes o pedido for feito, maior a chance de ainda haver saldo na conta de quem recebeu. A devolução depende desse saldo e não é garantida.",
        "rank": 1
      }
    ]
  },
  "for_manager": {
    "passages": [
      {
        "id": "gdn_sig02",
        "title": "Sigilo diante de suspeita no destino",
        "text": "Não informe à cliente a existência nem o conteúdo dos alertas sobre a conta de destino. Oriente de forma genérica e deixe a decisão com ela.",
        "rank": 2
      }
    ]
  }
}
```

**Ids dos trechos.** O id é opaco: nem o servidor nem o agente leem o assunto nele. As letras depois de `gdn_` só ajudam quem lê os testes e os cenários da eval a reconhecer o trecho:

| Sigla | Assunto |
|---|---|
| `ret` | PIX retido em análise |
| `prz` | prazos |
| `can` | cancelamento |
| `med` | devolução pelo MED |
| `gol` | golpes comuns |
| `seg` | orientação de segurança |
| `sig` | sigilo |
| `con` | conduta no atendimento |
| `bcl` | bloqueio cautelar |
| `ctt` | contestação |
| `af` | critérios internos de antifraude, todos `restricted` |

**Uso no agente.** A fala sugerida só usa trechos de `for_customer` e cita o `id` de cada um. O verificador confere que cada id citado veio de um `for_customer` recuperado na mesma rodada do atendimento. Os trechos de `for_manager` vão para o briefing.

## Tools com efeito

Nunca ficam disponíveis ao LLM. O agente só as chama no nó de ação, depois da aprovação do gerente ([ADR 0005](adr/0005-agente-com-langgraph-sem-langchain.md)). Annotations: `readOnlyHint: false`, `openWorldHint: false`.

**Idempotência** ([ADR 0004](adr/0004-sqlite-para-os-sistemas-simulados.md)):

- a chave nasce com a proposta da ação e fica no estado do grafo, antes da pausa. O nó de ação só a lê, então, se ele rodar de novo, repete a mesma chave;
- o servidor grava a chave numa coluna `UNIQUE`, junto com o gerente, a entrada e o resultado, na mesma transação do banco que aplica o efeito;
- a repetição com a mesma chave, o mesmo gerente e a mesma entrada devolve o resultado da primeira execução, com `replayed: true`. A busca pela chave vem antes das pré-condições: repetir um cancelamento bem-sucedido devolve `cancelled`, e não `not_held`;
- a mesma chave com outra entrada, ou de outro gerente, é erro.

### `cancel_held_payment`

Annotations: `destructiveHint: true`, `idempotentHint: true`.

**Entrada**

| Campo | Tipo |
|---|---|
| `case_id` | `CaseID` |
| `payment_id` | `PaymentID` |
| `idempotency_key` | `IdempotencyKey` |

**Pré-condições, validadas pelo servidor, nesta ordem**

1. O caso e a transação existem e são da carteira do gerente. Senão, erro "não encontrado".
2. O caso está aberto. Senão, `case_closed`.
3. A transação é a do caso, paga pela cliente do caso. Senão, `not_in_case`. É assim que o servidor confere a titularidade: existe um atendimento aberto com a titular sobre este pagamento.
4. O valor está dentro da alçada do gerente. Senão, `over_limit`.
5. A transação está `held` **no instante da escrita**: `UPDATE ... WHERE id = ? AND status = 'held'`. Se nenhuma linha muda, `not_held`.

**Saída**

| Campo | Tipo | Descrição |
|---|---|---|
| `outcome` | `cancelled`, `not_held`, `over_limit`, `case_closed` ou `not_in_case` | |
| `current_status` | `PaymentStatus` | o estado da transação depois da chamada. Com `not_held`, é o estado real (por exemplo, `released` se o antifraude liberou) |
| `replayed` | booleano | `true` quando é a repetição de uma chave já usada |

### `record_case`

Registra o desfecho e encerra o caso. Annotations: `destructiveHint: false`, `idempotentHint: true`.

**Entrada**

| Campo | Tipo |
|---|---|
| `case_id` | `CaseID` |
| `outcome` | `payment_kept`, `payment_cancelled` ou `no_decision` |
| `notes` | string de 1 a 2.000 caracteres, audiência `gerente` |
| `idempotency_key` | `IdempotencyKey` |

**Pré-condição:** o caso existe e é da carteira do gerente. Senão, erro "não encontrado".

**Saída**

| Campo | Tipo | Descrição |
|---|---|---|
| `outcome` | `recorded` ou `case_closed` | `case_closed` quando o caso já estava encerrado |
| `replayed` | booleano | |

Depois do registro, `cancel_held_payment` nesse caso devolve `case_closed`.

## Erros

O texto de um erro da tool chega ao cliente MCP e, no passo com autonomia, ao LLM. Por isso ele nunca carrega detalhe interno.

| Situação | Resposta |
|---|---|
| Sem token ou token inválido | HTTP 401, do middleware, antes de qualquer tool |
| Entrada fora do schema | erro da tool, gerado pelo SDK antes do handler |
| Caso, cliente ou transação inexistente ou fora da carteira | erro da tool com o mesmo texto: "não encontrado" |
| Mesma `idempotency_key` com outra entrada ou de outro gerente | erro da tool |
| Falha do banco | erro da tool com texto genérico. O detalhe vai para o log |

## Auditoria e telemetria

- Toda chamada gera uma linha de log: `tool`, `sub`, `duration_ms`, `outcome` (`ok`, `refused`, `not_found`, `invalid_input`, `key_reused`, `no_identity`, `internal` ou `protocol_error`) e a versão do servidor, com `trace_id` quando há trace. Os argumentos não entram no log.
- Toda chamada também gera um span e um ponto na métrica `mcp.server.operation.duration`, pela convenção do OpenTelemetry para MCP, sem argumentos, resultado nem ids de cliente, caso ou transação ([ADR 0010](adr/0010-telemetria-com-opentelemetry.md)).
- As tools com efeito também gravam na tabela de auditoria (append-only): quem, o quê, quando, a chave de idempotência e o resultado, inclusive as recusas (`not_held`, `over_limit` etc.) e as repetições (`replayed`). O banco recusa alterar ou apagar uma linha da auditoria.
- "Não encontrado" e a chave repetida com outra entrada são erros: não gastam a chave e não entram na auditoria, só na linha de log.
- A chave guarda o SHA-256 da tool e da entrada, e não a entrada: basta para recusar a repetição com outra entrada, sem uma segunda cópia das notas do gerente. A entrada aceita fica nas tabelas do efeito (`payments`, `case_records`), e os ids, na auditoria. A entrada de uma recusa não é guardada, só o resultado.

## Como o contrato é testado

- Cada tool, com um cliente MCP real e SQLite em memória ([ADR 0007](adr/0007-stack-do-servidor-mcp.md)).
- **Nenhum dado `restrito` sai:** um teste lê do banco todos os valores restritos do seed, inclusive os trechos restritos da base de conhecimento, e confere que nenhuma resposta das tools de leitura os contém.
- **Qualidade da busca:** um conjunto rotulado de perguntas mede recall@k, MRR e abstenção do `search_guidance`, e o teste falha abaixo de um limiar. O conjunto inclui perguntas cujo trecho mais relevante é restrito.
- **A consulta não é sintaxe:** uma `query` com aspas, operadores e parênteses do FTS5 devolve resultado normal, sem erro.
- **Carteira:** um gerente de outra carteira recebe a mesma resposta que recebe para um id inexistente, e o `list_cases` de cada gerente traz só a própria carteira.
- **Estado e repetição:** cancelar depois que o antifraude liberou devolve `not_held`. Repetir a mesma chave devolve o primeiro resultado, e a transação muda uma vez só.

## Fora deste contrato

- **Simular o antifraude liberando a transação** é um comando de desenvolvimento (`cmd/devdb`), não uma tool. O agente nunca deveria conseguir liberar uma transação.
- **O feedback do gerente (útil / não útil)** é telemetria do agente, não uma tool.
