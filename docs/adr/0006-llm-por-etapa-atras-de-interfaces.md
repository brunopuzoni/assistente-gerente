# ADR 0006: Claude como LLM, com modelo por etapa e atrás de interfaces

- **Status:** aceito
- **Data:** 2026-12-05 (revisto em 2026-12-07: Haiku 5.5 em todas as etapas)

## Contexto

O agente ([ADR 0005](0005-agente-com-langgraph-sem-langchain.md)) usa um LLM em quatro etapas, com exigências diferentes:

| Etapa | O que faz | O que pesa |
|---|---|---|
| Classificar a fala do gerente | Escolhe a intenção num conjunto fechado (`third_party_question`, `deadline_question`, `account_question`, `cancel_request`, `open_question`, `other`: pergunta sobre o terceiro, sobre o prazo, sobre a conta, pedido de cancelamento, outra pergunta clara, relato sem pergunta clara) | Acerto e latência. A saída alimenta uma decisão do código |
| Resumir o handoff e montar o briefing | Resume a conversa do app, incluindo o que o app já informou à cliente | Fidelidade ao que foi dito |
| Redigir a fala sugerida | Escreve para a cliente, só com dados `cliente`, no tom do banco | Qualidade do texto em português e tom |
| Passo com autonomia limitada | Escolhe entre as tools de leitura para responder a uma pergunta aberta da cliente, relatada pelo gerente | Uso correto de tools, dentro de um limite de chamadas |

Restrições que valem para todas:

- **O gerente está com a cliente na frente.** Cada etapa precisa responder em poucos segundos.
- **Os dados vão para fora.** Cada provedor de modelo é mais um lugar que recebe dados do atendimento, mesmo minimizados.
- **A demo é ao vivo**, com uma única chave de API. Cada dependência externa é um ponto de falha.
- **Testes nunca chamam um LLM de verdade.**

Para a classificação, avaliamos também os modelos de decisão (Jev, da TypeSafe, e Clef, da Cloudflare). Em vez de gerar texto, eles pontuam as opções de um conjunto fechado e devolvem probabilidades.

## Decisão

**Um provedor: Claude, pela API da Anthropic, com o SDK oficial de Python (`anthropic`).**

**Duas interfaces no agente**, cada uma com uma implementação fake para os testes:

- `IntentClassifier`: recebe a fala do gerente e o PIX do atendimento como a cliente o vê (a seção `for_customer`), e devolve uma intenção do conjunto fechado. Sem o PIX, uma pergunta sobre outro pagamento da cliente parecia ser sobre ele. Uma resposta fora do conjunto vira `other`, e o código trata `other` pedindo ao gerente que reformule. `open_question` vai para o passo com autonomia.
- `LanguageModel`: geração de texto e o loop de tool use do passo com autonomia limitada.

**Modelo por etapa, em configuração, com o Claude Haiku 5.5 (`claude-haiku-5-5`) em todas.** O que muda entre as etapas é o esforço (`effort`), que controla quanto o modelo raciocina antes de responder:

| Etapa | Modelo | Esforço | Como |
|---|---|---|---|
| Classificação | Haiku 5.5 | `low` | Saída estruturada, com a intenção restrita a um enum |
| Resumo e briefing | Haiku 5.5 | a medir | Texto |
| Fala sugerida | Haiku 5.5 | `low` (era `medium` até 09/12) | Texto, depois verificado pelo verificador de vazamento |
| Passo com autonomia | Haiku 5.5 | `low` (era `medium` até 09/12) | Tool use só com as tools de leitura, com no máximo três leituras |

O Haiku 5.5 é o primeiro Haiku com controle de esforço, o que dá a cada etapa um ajuste de qualidade sem trocar de modelo. O Claude Sonnet 5.5 (`claude-sonnet-5-5`) custa cerca de 20 vezes mais por token e é mais lento, e nenhuma etapa tem, até aqui, sinal de que precise dele.

**A medição confirma ou muda a escolha.**
- Um conjunto de falas de gerente em português, rotuladas à mão, mede o acerto da classificação por intenção e a latência.
- Os cenários de avaliação rodam as etapas de texto e o passo com autonomia com o Haiku 5.5 e com o Sonnet 5.5, e comparam qualidade, latência e custo. Uma etapa só passa para o Sonnet 5.5 se a diferença de qualidade compensar ser mais lento e mais caro. Antes disso, vale medir o Haiku 5.5 com um esforço maior.
- **Medido em 09/12 ([avaliação](../avaliacao.md), [ADR 0011](0011-avaliacao-do-agente.md)): o Haiku 5.5 fica nas três etapas.** Com o `classify-v5`, os dois modelos acertaram todas as falas rotuladas, as de ajuste e as novas, e passaram em todos os cenários. Não houve diferença de qualidade a pagar. O Sonnet 5.5 custou 17 vezes mais por execução e, ao contrário do esperado, foi mais rápido: rodada de 2,4 s contra 4,1 s. A diferença vem do raciocínio, não do modelo. Com o mesmo esforço `medium` na fala, o Haiku 5.5 gera cerca de 700 tokens de saída, contra 180 do Sonnet 5.5, porque `medium` é o padrão do Haiku e fica abaixo do padrão do Sonnet. Se a latência da fala pesar, a alavanca é baixar o esforço do Haiku 5.5, medido pela mesma avaliação.
- **Esforço `low` na fala e no passo com autonomia, medido em 09/12.** Os cenários rodaram três vezes em cada opção, intercaladas: `medium`, `low` e raciocínio desligado. Com `low`, a fala caiu de 3,6 s para 1,7 s (de cerca de 640 para 200 tokens de saída), e a rodada caiu de 3,9 s para 2,7 s. A qualidade ficou igual: a única falha foi da asserção ("Não posso prometer que o valor vai cair amanhã" batia no termo proibido), e os termos passaram a pegar só a promessa. O raciocínio desligado foi mais rápido (rodada de 2,1 s), mas o passo com autonomia deixou de chamar as tools, respondeu sobre o PIX errado e escreveu o próprio raciocínio na fala. Uma fala também repetiu as 72 horas depois da liberação. Por isso ficou de fora. A avaliação oficial com `low` está na [avaliação](../avaliacao.md): todas as falas rotuladas e todos os cenários (39/39), com a rodada em 2,8 s (p95 6,2 s), contra 3,6 s (p95 6,8 s) na execução anterior com `medium`.

**Prompts versionados no repositório.** Cada chamada registra na telemetria a etapa, o modelo, a versão do prompt, a latência e os tokens.

**O que nunca vai ao modelo:** dados `restrito` e o token do gerente.

**Se o LLM falhar**, o atendimento continua. Os fatos e o contexto do gerente vêm do código e aparecem no briefing sem resumo. A fala sugerida fica indisponível, e o agente avisa.

## Alternativas consideradas

| Alternativa | Por que não |
|---|---|
| Modelo de decisão (Clef-flash ou Jev) na classificação | Tem um ponto forte real: devolve probabilidades, e o código poderia exigir uma confiança mínima antes de seguir. Mas acrescenta um segundo provedor recebendo dados do atendimento, uma segunda chave e mais um ponto de falha na demo. O suporte a português não está documentado. No Decision Index, da Artificial Analysis, um benchmark independente de classificação e decisão, o Haiku 5.5 com esforço baixo acerta mais que o Jev, sendo mais lento e mais caro por tarefa. No volume da POC (poucas classificações por atendimento), essa diferença de custo e latência não é perceptível. Fica como experimento: uma segunda implementação de `IntentClassifier`, medida no mesmo conjunto rotulado |
| Modelo maior (Claude Opus 5.5) nas etapas de texto | Desproporcional à tarefa: textos curtos, contexto pequeno e decisões já tomadas pelo código. Traria mais latência e custo sem ganho esperado |
| Sonnet 5.5 nas etapas de texto, como ponto de partida | Foi o desenho inicial. Começar pelo modelo mais caro e descer só com medição inverte o ônus: o Haiku 5.5 com esforço ajustável cobre as etapas, e o Sonnet 5.5 fica como alternativa medida na avaliação. O modelo continua em configuração, por etapa, então a troca é uma variável |
| Gateway com vários provedores | Mais uma camada sem ganho. As interfaces já isolam o provedor |
| Modelo local (Ollama) | Sem custo de API e sem dados saindo da máquina, mas com qualidade inferior em português e dependente do hardware da demo |

## Consequências

- Dependência nova: `anthropic`. A chave fica no `.env`, fora do repositório.
- Os testes do fluxo usam os fakes. Só a avaliação chama a API, sob demanda, com o custo registrado.
- Trocar modelo é configuração. Trocar provedor é uma nova implementação das interfaces, sem mexer no grafo.
- Adotar um modelo de decisão no futuro traria uma regra nova para o código: abaixo de uma confiança mínima, pedir confirmação ao gerente.
