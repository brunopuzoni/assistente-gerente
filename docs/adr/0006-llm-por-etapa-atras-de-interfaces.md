# ADR 0006: Claude como LLM, com modelo por etapa e atrás de interfaces

- **Status:** aceito
- **Data:** 2026-12-05

## Contexto

O agente ([ADR 0005](0005-agente-com-langgraph-sem-langchain.md)) usa um LLM em quatro etapas, com exigências diferentes:

| Etapa | O que faz | O que pesa |
|---|---|---|
| Classificar a fala do gerente | Escolhe a intenção num conjunto fechado (`third_party_question`, `deadline_question`, `account_question`, `cancel_request`, `other`: pergunta sobre o terceiro, sobre o prazo, sobre a conta, pedido de cancelamento, outra) | Acerto e latência. A saída alimenta uma decisão do código |
| Resumir o handoff e montar o briefing | Resume a conversa do app, incluindo o que o app já informou à cliente | Fidelidade ao que foi dito |
| Redigir a fala sugerida | Escreve para a cliente, só com dados `cliente`, no tom do banco | Qualidade do texto em português e tom |
| Passo com autonomia limitada | Escolhe entre as tools de leitura para responder a uma pergunta aberta do gerente | Uso correto de tools, dentro de um limite de chamadas |

Restrições que valem para todas:

- **O gerente está com a cliente na frente.** Cada etapa precisa responder em poucos segundos.
- **Os dados vão para fora.** Cada provedor de modelo é mais um lugar que recebe dados do atendimento, mesmo minimizados.
- **A demo é ao vivo**, com uma única chave de API. Cada dependência externa é um ponto de falha.
- **Testes nunca chamam um LLM de verdade.**

Para a classificação, avaliamos também os modelos de decisão (Jev, da TypeSafe, e Clef, da Cloudflare). Em vez de gerar texto, eles pontuam as opções de um conjunto fechado e devolvem probabilidades.

## Decisão

**Um provedor: Claude, pela API da Anthropic, com o SDK oficial de Python (`anthropic`).**

**Duas interfaces no agente**, cada uma com uma implementação fake para os testes:

- `IntentClassifier`: recebe a fala do gerente e devolve uma intenção do conjunto fechado. Uma resposta fora do conjunto vira `other`, e o código trata `other` pedindo ao gerente que reformule.
- `LanguageModel`: geração de texto e o loop de tool use do passo com autonomia limitada.

**Modelo por etapa, em configuração.** O ponto de partida é:

| Etapa | Modelo | Como |
|---|---|---|
| Classificação | Claude Haiku 5.5 (`claude-haiku-5-5`) | Saída estruturada, com a intenção restrita a um enum |
| Resumo e briefing | Claude Sonnet 5.5 (`claude-sonnet-5-5`) | Texto |
| Fala sugerida | Claude Sonnet 5.5 | Texto, depois verificado pelo verificador de vazamento |
| Passo com autonomia | Claude Sonnet 5.5 | Tool use só com as tools de leitura, com limite de chamadas |

**A escolha final sai de medição.**
- Um conjunto de falas de gerente em português, rotuladas à mão, mede o acerto da classificação por intenção e a latência.
- Os cenários de avaliação rodam as etapas de texto e o passo com autonomia com o Haiku 5.5 e com o Sonnet 5.5, e comparam qualidade, latência e custo. O Sonnet 5.5 custa cerca de 20 vezes mais por token. Ele só fica numa etapa se a diferença de qualidade compensar ser mais lento e mais caro. Onde não compensar, a etapa passa a usar o Haiku 5.5.

**Prompts versionados no repositório.** Cada chamada registra na telemetria a etapa, o modelo, a versão do prompt, a latência e os tokens.

**O que nunca vai ao modelo:** dados `restrito` e o token do gerente.

**Se o LLM falhar**, o atendimento continua. Os fatos e o contexto do gerente vêm do código e aparecem no briefing sem resumo. A fala sugerida fica indisponível, e o agente avisa.

## Alternativas consideradas

| Alternativa | Por que não |
|---|---|
| Modelo de decisão (Clef-flash ou Jev) na classificação | Tem um ponto forte real: devolve probabilidades, e o código poderia exigir uma confiança mínima antes de seguir. Mas acrescenta um segundo provedor recebendo dados do atendimento, uma segunda chave e mais um ponto de falha na demo. O suporte a português não está documentado, os benchmarks são do fornecedor, e o volume (poucas classificações por atendimento) não torna perceptível o ganho de custo e latência. Fica como experimento: uma segunda implementação de `IntentClassifier`, medida no mesmo conjunto rotulado |
| Modelo maior (Claude Opus 5.5) nas etapas de texto | Desproporcional à tarefa: textos curtos, contexto pequeno e decisões já tomadas pelo código. Traria mais latência e custo sem ganho esperado |
| Um modelo só para todas as etapas | Mais simples de configurar, mas a classificação não precisa de um modelo maior. Com o modelo por etapa em configuração, essa opção continua a uma linha de distância, se a medição apontar para ela |
| Gateway com vários provedores | Mais uma camada sem ganho. As interfaces já isolam o provedor |
| Modelo local (Ollama) | Sem custo de API e sem dados saindo da máquina, mas com qualidade inferior em português e dependente do hardware da demo |

## Consequências

- Dependência nova: `anthropic`. A chave fica no `.env`, fora do repositório.
- Os testes do fluxo usam os fakes. Só a avaliação chama a API, sob demanda, com o custo registrado.
- Trocar modelo é configuração. Trocar provedor é uma nova implementação das interfaces, sem mexer no grafo.
- Adotar um modelo de decisão no futuro traria uma regra nova para o código: abaixo de uma confiança mínima, pedir confirmação ao gerente.
