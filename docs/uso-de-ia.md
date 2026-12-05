# Uso de IA no desenvolvimento

O case permite o uso de assistentes de IA. Este documento registra como usei a IA, quais decisões tomei e como o resultado foi validado. Ele é atualizado ao longo do projeto.

## Como trabalhei

- **Ferramenta:** Claude Code, como par de programação.
- **Divisão:** eu defino o problema, o escopo e as decisões técnicas. A IA levanta alternativas, escreve a maior parte do código e rascunha a documentação. Todo diff passa pela minha revisão antes do commit.
- **Validação:** revisão de código, testes automatizados e avaliação por cenários.
- **Contexto para o agente de código:** as regras e as convenções do projeto ficam no [AGENTS.md](../AGENTS.md), mantido junto com o código.

## Registro de decisões

As decisões com trade-off técnico também viram ADR. Aqui fica como cada uma foi tomada.

| Data | Decisão | Como chegamos nela |
|---|---|---|
| 2026-12-05 | **Tema:** cliente PF com um PIX retido por suspeita na conta de destino, encaminhada do IAI ao gerente ([ADR 0001](adr/0001-tema-pix-retido-e-audiencias.md)) | Comparamos várias opções (renegociação de dívidas, próxima melhor ação na carteira, suitability, golpe em andamento, explicação de crédito). Escolhi o pagamento retido porque ele responde por que o cliente precisa do gerente e não do IAI: falta de informação no app, urgência, medo e julgamento humano |
| 2026-12-05 | **Ideia central:** o mesmo fato, audiências diferentes | Ao mapear o que o gerente pode ou não dizer nesse cenário (sigilo bancário, dever de não dar ciência), a IA propôs classificar cada dado por audiência. Adotei como eixo da solução porque ela resolve o dilema do gerente, que precisa saber mais do que pode dizer, e transforma uma restrição legal num controle verificável em código, em vez de depender de uma instrução no prompt |
| 2026-12-05 | **O IAI real como referência de fronteira e de tom** | Coletei conversas reais com o IAI sobre PIX suspeito, bloqueios e o papel do gerente, e usei a IA para analisá-las. Confirmaram a premissa (para conta bloqueada, "o motivo exato precisa ser confirmado pelo gerente") e mudaram o desenho: o briefing passa a dizer o que o app já informou, a fala segue o tom do banco e o gerente avalia cada sugestão |
| 2026-12-05 | **Escopo:** um atendimento de ponta a ponta, com a decisão de manter ou cancelar a transação | O case pede o atendimento de um gerente com um cliente. Para dar profundidade, avaliei um segundo roteiro (a conta da cliente bloqueada) e preferi aprofundar o primeiro com a decisão de manter ou cancelar: ela traz uma ação com consequência sem dobrar o escopo. A conta bloqueada, a fila proativa da carteira e o golpe em andamento ficam como evolução ([escopo](escopo.md)) |
| 2026-12-05 | **Fundações técnicas:** dados em memória atrás de interfaces e autenticação por JWT com autorização no servidor ([ADR 0002](adr/0002-dados-em-memoria-atras-de-interfaces.md), [ADR 0003](adr/0003-autenticacao-jwt-e-autorizacao-no-servidor.md)) | Avaliamos SQLite, Postgres e OAuth completo com um IdP. Optei pelo que mantém o servidor no papel de BFF que ele teria em produção e deixa a autorização fora do alcance do LLM, registrando o que faltaria para produção |
| 2026-12-05 | **Revisão: SQLite no lugar dos dados em memória** ([ADR 0004](adr/0004-sqlite-para-os-sistemas-simulados.md), substitui o 0002) | Revi a decisão ao detalhar as ações com efeito. O risco real não são dois gerentes ao mesmo tempo, e sim o gerente agir sobre um dado lido minutos antes (o antifraude pode liberar a transação no meio da conversa) e o agente repetir uma chamada. Isso pede uma condição de estado verificada no banco e uma chave de idempotência. Avaliei o Postgres e fiquei com o SQLite, porque o banco representa os sistemas simulados, e não a arquitetura do MCP |
| 2026-12-05 | **Agente com LangGraph, sem LangChain** ([ADR 0005](adr/0005-agente-com-langgraph-sem-langchain.md)) | Comparei Python puro, LangGraph com e sem LangChain, PydanticAI e SDKs de agente autônomo. Adotei o LangGraph, que eu ainda não tinha usado na prática, só para o que ele resolve bem (roteamento, pausa para aprovação, checkpoint), e mantive explícitas as chamadas ao LLM e ao MCP, que precisam ser auditáveis. Os nós são funções comuns, o que deixa a decisão reversível |
| 2026-12-05 | **LLM: Claude, com modelo por etapa e atrás de interfaces** ([ADR 0006](adr/0006-llm-por-etapa-atras-de-interfaces.md)) | Considerei usar um modelo de decisão (Clef, da Cloudflare) na classificação da fala do gerente, pelas probabilidades que ele devolve. Mantive um único provedor para não mandar dados do atendimento a mais um lugar nem acrescentar um ponto de falha à demo ao vivo. A interface do classificador deixa a troca barata. Descartei o Opus por ser desproporcional à tarefa e comparo o Haiku com o Sonnet em cada etapa: o Sonnet só fica onde a qualidade compensar o custo e a latência |
