# ADR 0005: Agente orquestrado com LangGraph, sem LangChain

- **Status:** aceito
- **Data:** 2026-12-05

## Contexto

O agente conduz o atendimento descrito no [ADR 0001](0001-tema-pix-retido-e-audiencias.md). Ele precisa de:

1. **Estado por atendimento:** o caso, os fatos, as falas sugeridas e as ações pendentes.
2. **Várias rodadas:** o gerente relata o que a cliente disse, o agente responde, e isso se repete.
3. **Roteamento em código**, pelo estado do sistema (a transação está retida?) e pela intenção classificada.
4. **Pausa para aprovação humana** antes de qualquer ação com efeito, e retomada depois da resposta do gerente.
5. **Persistência da sessão**, para retomar o atendimento se o processo cair ou se o gerente voltar depois.
6. **Um passo com autonomia limitada:** para perguntas abertas do gerente, o LLM escolhe entre as tools de leitura, com limite de chamadas.

O case exige fluxos determinísticos, então o roteamento e os bloqueios precisam estar no código, visíveis e testáveis. Além disso, as chamadas ao LLM e ao MCP precisam ser **auditáveis**: o que vai ao modelo passa pelo controle de audiência e pela minimização de dados.

## Decisão

**LangGraph como orquestrador do fluxo, e só isso.**

- **Estado tipado** do atendimento num `StateGraph`. Cada etapa do fluxo é um **nó**, e os nós são funções Python comuns, testáveis sem o grafo.
- **Arestas condicionais** fazem o roteamento em código: o roteiro pelo estado da transação e a política pela intenção classificada.
- **`interrupt()` e `Command(resume=...)`** fazem a pausa para aprovação do gerente e a retomada.
- **Checkpointer SQLite**, com `thread_id` igual ao id do atendimento. O estado é salvo a cada passo e a sessão pode ser retomada. É um banco do agente, separado do banco do servidor MCP ([ADR 0004](0004-sqlite-para-os-sistemas-simulados.md)).
- **O grafo é exportado como diagrama** e versionado nas docs. O fluxo da apresentação é o mesmo que roda.

**Sem LangChain:**

- **LLM:** SDK oficial do provedor, atrás de uma interface nossa, com uma implementação fake para os testes. Nenhum chat model do LangChain.
- **MCP:** SDK oficial de MCP para Python. Nenhum adaptador de tools do LangChain.
- **Passo com autonomia limitada:** um loop de tool use nosso, dentro de um nó, só com as tools de leitura e com limite de chamadas. As tools com efeito nunca ficam disponíveis ao LLM.
  - As tools que o modelo vê são do agente, presas ao caso, e não as do MCP cruas: o modelo escolhe o que ler, mas não de quem. Hoje é uma, a leitura dos pagamentos recentes da cliente. Os fatos do caso já vão no prompt, e expô-los como tools só somaria idas e voltas.
  - O resultado volta ao modelo só com as seções `for_customer`. O agente guarda os pagamentos inteiros para o verificador conferir a fala contra as seções do gerente de tudo o que foi lido.
  - No máximo três leituras por pergunta. Passado o limite, a última chamada sai com `tool_choice` `none`, e o modelo responde com o que já leu.

**Regra para efeitos colaterais.** Ao retomar depois de um `interrupt()`, o LangGraph executa de novo, desde o começo, o nó que pediu a pausa. Por isso:
- nenhum efeito colateral acontece antes de um `interrupt()` no mesmo nó;
- as ações com efeito ficam num nó próprio, depois da aprovação, e sempre levam a chave de idempotência do [ADR 0004](0004-sqlite-para-os-sistemas-simulados.md). Mesmo que o nó rode duas vezes, a ação acontece uma vez só.

## Alternativas consideradas

| Alternativa | Por que não |
|---|---|
| Python puro, com uma máquina de estados própria | Funciona, mas pausa, retomada, persistência e serialização do estado seriam código de infraestrutura escrito do zero, sem diferenciar a solução. Fica como rota de fuga (ver Consequências) |
| LangGraph com o ecossistema LangChain (chat models, adaptadores de MCP) | Menos código, mas põe camadas de terceiros justamente nas chamadas que precisam de controle exato do que vai ao modelo e do que volta das tools |
| PydanticAI | Boa tipagem e suporte a MCP, mas não traz vantagem clara sobre o LangGraph para um fluxo com pausa e checkpoint |
| SDKs de agente autônomo (loop livre de tool use) | São orientados a o modelo decidir o próximo passo, o oposto do fluxo determinístico que o case pede |

## Consequências

- Dependências novas: `langgraph` e `langgraph-checkpoint-sqlite`. O `langgraph` traz o `langchain-core` e o `langsmith` como dependências transitivas. O agente não usa nada deles: o único import é o tipo `RunnableConfig`, que é o tipo da configuração na própria API do LangGraph (onde vai o `thread_id`). O `langsmith` só envia traces com `LANGSMITH_TRACING` (ou `LANGCHAIN_TRACING_V2`) ligado, e o estado do grafo tem dados da cliente, então o agente não pode rodar com essa variável ligada.
- **O checkpoint só reconstrói os tipos do estado.** Ler um tipo arbitrário de um checkpoint é um vetor de execução de código. O serializador recebe a lista dos modelos permitidos, derivada das anotações do estado, e um teste confere que todo campo volta com o tipo original.
- Os nós são testados isoladamente, e o grafo inteiro é testado com o LLM fake, sem chamar a API.
- **Reversibilidade:** como os nós não dependem do LangGraph, trocar o grafo por um loop próprio custa horas, não dias. Se o framework atrapalhar mais do que ajudar, essa troca é o plano.
- O diagrama do grafo entra na documentação e na apresentação.
