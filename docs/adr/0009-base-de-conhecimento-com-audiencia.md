# ADR 0009: Base de conhecimento com audiência, busca lexical e avaliação da recuperação

- **Status:** aceito
- **Data:** 2026-12-06

## Contexto

As tools de leitura recuperam **dados**: o caso, a cliente e a transação. O gerente também precisa de **conhecimento**, que não está em nenhum registro:

- "Ela ainda pode pedir a devolução pelo MED?"
- "Qual é o prazo de uma análise de segurança?"
- "O que eu posso dizer quando há suspeita na conta de destino?"
- "O que orientar antes de ela decidir cancelar?"

Sem uma fonte, essas respostas sairiam do conhecimento geral do modelo: sem citação, sem garantia de estarem atualizadas e sem controle do que pode chegar à cliente.

Recuperar conhecimento num banco tem as mesmas exigências que recuperar dados:

1. **Controle de acesso.** Parte do conhecimento pode ser dita à cliente (como ela se protege de golpes). Parte é procedimento interno (o que o gerente não pode revelar e por quê). Parte é restrita (os critérios de alerta do antifraude). A busca não pode devolver um trecho a quem não pode lê-lo, por mais relevante que ele seja.
2. **Qualidade medida.** "A busca parece boa" não basta. A recuperação precisa de métricas e de uma regressão que a proteja.
3. **Rastreabilidade.** O que a fala diz sobre regras precisa apontar para o trecho de onde veio.
4. **Saber quando não há resposta.** Sem trecho relevante, o agente deve dizer que não encontrou na base, e não improvisar uma regra.

## Decisão

**Uma base de conhecimento no servidor MCP, com audiência por trecho, exposta por uma tool de leitura: `search_guidance`.** O contrato está em [contrato das tools](../contrato-das-tools.md).

**O corpus.** Um manual do gerente fictício, com cerca de 40 a 50 trechos curtos sobre PIX, MED, prazos de análise, golpes comuns, bloqueio cautelar, contestação e sigilo. As regras são inspiradas nas regras públicas do PIX, simplificadas e fictícias, como o resto dos dados. Cada trecho tem um id opaco, um título, o texto e uma audiência:

| Audiência | Exemplo | Sai do servidor? |
|---|---|---|
| `cliente` | Como confirmar um recebedor por um canal independente | Sim, em `for_customer` |
| `gerente` | O que não dizer quando há suspeita na conta de destino | Sim, em `for_manager` |
| `restrito` | Critérios de alerta do antifraude | Não |

Os trechos restritos existem pelo mesmo motivo dos alertas da transação ([ADR 0008](0008-audiencia-na-estrutura-da-resposta.md)): sem eles, a garantia de que nada restrito sai não teria o que provar.

**A audiência é filtrada no banco, antes do ranking.** A consulta aplica a audiência no `WHERE`, junto com a busca, e só depois ordena e corta os k melhores. Um trecho restrito nunca disputa uma vaga no resultado. Filtrar depois do top-k teria dois defeitos: resultados a menos quando um restrito ocupasse uma vaga, e um vazamento sempre que o filtro fosse esquecido. A resposta segue o ADR 0008: os trechos `cliente` vão em `for_customer` e os `gerente` em `for_manager`, e não há onde pôr um trecho restrito.

**Busca lexical com o FTS5 do próprio SQLite**, com ranking BM25 e um tokenizador que ignora acentos ("devolucao" encontra "Devolução"). Sem serviço novo, sem banco vetorial e sem provedor de embeddings. A pergunta do gerente não sai do servidor.

**A consulta é tratada como texto, nunca como sintaxe de busca.** O servidor separa os termos, descarta as palavras vazias do português e monta a expressão do FTS5. Aspas, operadores ou parênteses na pergunta não mudam a consulta nem a quebram.

**A busca fica atrás de uma interface `Retriever` no servidor.** A tool não sabe se o ranking é lexical, vetorial ou híbrido.

**A recuperação é avaliada sem LLM, na CI.** Um conjunto rotulado de perguntas de gerente, com os trechos esperados para cada uma, mede:

- **recall@k:** o trecho certo aparece entre os k primeiros;
- **MRR:** em que posição ele aparece;
- **abstenção:** perguntas sem resposta na base devolvem `found: false`.

O conjunto também inclui perguntas cujo trecho mais relevante é restrito, para provar que ele não aparece. O teste roda com o resto dos testes Go e falha abaixo de um limiar. Qualidade de recuperação vira regressão testada.

**Abstenção com um score mínimo e uma cobertura mínima.** Um trecho é descartado se o score ficar abaixo do mínimo, calibrado no conjunto rotulado, ou se tiver menos da metade dos termos da pergunta. Sem trecho, a resposta é `found: false`, e o agente diz ao gerente que não encontrou na base.

A cobertura entrou na implementação. Com o score mínimo sozinho, 11 de 16 perguntas fora da base (cheque especial, segunda via do cartão) ainda recebiam trechos: o BM25 não é comparável entre perguntas, e uma única palavra rara da pergunta dá a um trecho fora do assunto um score maior que o da resposta certa a uma pergunta feita só de palavras comuns da base. Subir o score mínimo calaria a busca nas perguntas mais comuns. Com a cobertura, a abstenção foi de 5 para 15 em 16. O custo foi uma abstenção indevida a mais (de 2 para 3 em 35) e o recall@5 de 0,881 para 0,857. Os dois limites se completam: numa pergunta de um termo, a cobertura é sempre total, e é o score mínimo que corta a coincidência fraca.

- **Medido de novo em 10/12, com o conjunto ampliado** para 57 perguntas, 18 delas escritas depois da calibração: 41 com resposta na base e 16 sem. A cobertura leva a abstenção de 5 para 15 em 16, com uma abstenção indevida a mais (de 2 para 3 em 41), o recall@5 de 0,907 para 0,894 e o MRR de 0,882 para 0,858. A troca é a mesma da primeira medição. Os pisos do teste seguem esses números ([`guidance_eval_test.go`](../../mcp-server/internal/store/guidance_eval_test.go)).

**Citações verificadas no agente.** A fala sugerida cita o id de cada trecho que usa. O verificador do agente confere, em código, que cada id citado veio de um `for_customer` recuperado na mesma rodada do atendimento. Uma citação de trecho `gerente`, ou inventada, reprova a fala, como um vazamento.

**Onde a busca entra no fluxo:**

- **Por código:** para intenções conhecidas, o nó do grafo faz uma consulta fixa. Por exemplo, a orientação de segurança antes de um cancelamento. É determinístico e testável.
- **Pelo LLM:** no passo com autonomia limitada ([ADR 0005](0005-agente-com-langgraph-sem-langchain.md)), para perguntas abertas, como as outras tools de leitura.

## Alternativas consideradas

| Alternativa | Por que não |
|---|---|
| Responder com o conhecimento do próprio modelo | Sem citação, sem controle de audiência e sem como saber se a regra está certa |
| Texto fixo no agente para a orientação de segurança | Cobre um caso. Não responde às perguntas abertas, e o conhecimento fica espalhado pelo código |
| Embeddings e banco vetorial desde o início | Com cerca de 50 trechos, a busca lexical tende a bastar, e um provedor de embeddings receberia a pergunta do gerente. Fica como experimento, abaixo |
| Filtrar a audiência depois do top-k, ou no agente | Resultados a menos e um vazamento a cada esquecimento. O filtro precisa estar na consulta |
| Biblioteca de RAG pronta (LlamaIndex, LangChain) | Esconde justamente o filtro e o ranking, que são o centro desta decisão. E contraria o [ADR 0005](0005-agente-com-langgraph-sem-langchain.md) |

## Experimento previsto: busca híbrida

Com a interface `Retriever` e o conjunto rotulado prontos, a comparação é barata: uma segunda implementação que combina BM25 com similaridade de embeddings, medida nas mesmas métricas. Com esse volume, a similaridade é calculada em memória, sem banco vetorial. A escolha do provedor de embeddings (um serviço externo ou um modelo local) vira um adendo a este ADR, se o experimento rodar. O híbrido só substitui o BM25 se ganhar no conjunto. É o primeiro item a cair se faltar tempo, junto com a comparação de modelos do [ADR 0006](0006-llm-por-etapa-atras-de-interfaces.md).

## Consequências

- Uma migração nova (os trechos e o índice FTS5), o corpus embutido no binário e carregado pelo `make db-reset`, e uma tool a mais no catálogo.
- O teste de "nenhum restrito sai" passa a cobrir os trechos restritos da base.
- **Limite conhecido da busca lexical:** uma pergunta com outras palavras para o mesmo assunto ("quanto tempo demora a análise" contra "prazo") fica sem resposta. É o que a busca híbrida resolveria. No agente, o efeito é menor no passo com autonomia, porque o LLM escreve a pergunta da tool e tende a usar o vocabulário da descrição dela.
- O agente ganha a verificação de citações dentro do verificador de vazamento.
- **Os trechos que dizem o que não falar são só leitura do gerente.** Eles vão para o briefing, e nenhum código os usa: o verificador tem a própria lista fixa de termos e não barra uma promessa de prazo ou de resultado. Ligar as restrições da base ao verificador fica nas [ideias futuras](../escopo.md#ideias-futuras).
- O corpus é escrito com apoio de IA e revisado. Como é fictício, uma regra simplificada é aceitável. Uma regra que contradiga o que o app já disse à cliente não é.
- Em produção, a base viria de um sistema de gestão de conhecimento com a própria classificação, e a interface `Retriever` seria implementada sobre ele.
