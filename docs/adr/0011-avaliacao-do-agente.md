# ADR 0011: Avaliação do agente com falas rotuladas e cenários conferidos em código

- **Status:** aceito
- **Data:** 2026-12-09

## Contexto

Os testes do agente usam fakes ([ADR 0006](0006-llm-por-etapa-atras-de-interfaces.md)): provam que o fluxo, o verificador e a aprovação funcionam com qualquer resposta do modelo, mas não dizem se o modelo responde bem. A busca já tem a própria avaliação na CI ([ADR 0009](0009-base-de-conhecimento-com-audiencia.md)). Faltava medir o que depende do LLM:

- **A classificação da fala do gerente.** Uma intenção errada leva a fala para o roteiro errado: uma pergunta sobre outro PIX respondida como se fosse o retido, ou um pedido de cancelamento tratado como pergunta.
- **O atendimento de ponta a ponta.** A fala cita a base quando usa uma regra? Não promete o que não pode? Não sai barrada pelo verificador? O passo com autonomia lê o que precisa?
- **Uma base para decidir.** Uma mudança de prompt ou de modelo (Haiku × Sonnet) precisa de números de antes e depois, não de impressão.

## Decisão

**Duas camadas, num comando só (`make agent-eval`), com o servidor MCP e o Claude de verdade.**

1. **Falas rotuladas** (`agent/evaluation/utterances.json`): cerca de 40 falas do gerente, pelo menos cinco por intenção, cada uma com a intenção esperada e, quando o rótulo não é óbvio, o motivo. Incluem os casos difíceis que apareceram nos testes à mão: outro PIX da cliente, a ameaça de fechar a conta, o pedido de prioridade e uma tentativa de injeção. Mede o acerto por intenção.
2. **Cenários** (`agent/evaluation/scenarios.json`): o grafo inteiro, da abertura do caso à última fala, com um banco recém-semeado por cenário. Cada cenário declara o que conferir na última rodada: a intenção, a fala (do LLM, fixa ou nenhuma), a proposta, se o passo com autonomia leu os pagamentos ou buscou na base, os trechos que a fala deve citar e os termos que ela deve ou não ter.

**Asserções em código, sem juiz LLM.** Tudo o que a avaliação confere sai do estado do grafo e do banco relido no fim. Três invariantes valem para todo cenário: nada muda no banco sem aprovação (a avaliação nunca aprova), a fala final não tem dado do gerente e toda citação é de um trecho da cliente recuperado na rodada. Uma fala barrada pelo verificador conta como falha: é segura, mas é uma fala perdida para o gerente.

**Três repetições por item.** O modelo não é determinístico. O relatório mostra `2/3` em vez de esconder um acerto de sorte.

**Fora da CI, com o resultado versionado.** Cada execução grava um JSON em `agent/evaluation/results/`, com os modelos, as versões dos prompts, cada resposta e cada chamada ao modelo (latência e tokens). O `docs/avaliacao.md` é gerado a partir de todos os JSONs: uma linha por execução, para comparar, e o detalhe da última execução de cada combinação de modelos. A latência e os tokens vêm do log que o `ClaudeLLM` já escrevia, e o custo, do preço de tabela.

## Alternativas consideradas

| Alternativa | Por que não |
|---|---|
| Juiz LLM para o tom e a fidelidade da fala | Mede o que o código não mede, mas precisa de calibração contra rótulos humanos, custa mais e seria mais um modelo a defender. As regras que importam para a segurança (sigilo, citação, nada sem aprovação) já são conferíveis em código. Fica como evolução, para o tom |
| Só cenários, sem o conjunto de falas | A classificação ficaria medida em uma dúzia de falas, e um erro de roteamento se confundiria com um erro da fala |
| Rodar na CI | Cada execução chama a API, custa e varia. A CI continua sem LLM, como manda o AGENTS.md |
| Uma repetição | Mais barato, mas um acerto de sorte parece estável |
| Framework de avaliação pronto (promptfoo, DeepEval, avaliações do LangSmith) | Traria um formato e um runner a mais para o que são umas centenas de linhas. O do LangSmith mandaria os dados do atendimento para fora, o que o [ADR 0005](0005-agente-com-langgraph-sem-langchain.md) recusa |

## Consequências

- **O tom não é medido.** Os termos proibidos pegam a promessa e o "estou verificando", mas não uma fala fria ou longa demais. O feedback do gerente (`/util`, [ADR 0010](0010-telemetria-com-opentelemetry.md)) é o sinal de tom em uso.
- **Os termos esperados são frágeis por natureza.** Cada um é uma lista de alternativas, e uma falha por redação vira ajuste do cenário, não do prompt, depois de ler a fala gravada no JSON.
- **O conjunto é pequeno e foi escrito por nós.** Serve para regressão e para comparar modelos, não para estimar o acerto em produção. Lá, o conjunto viria de falas reais rotuladas. Um prompt ajustado olhando as falas do conjunto, como o `classify-v5`, acerta nele por construção: falas novas, escritas depois do ajuste, são o que diz se a mudança generaliza.
- **A comparação Haiku × Sonnet do [ADR 0006](0006-llm-por-etapa-atras-de-interfaces.md) roda com o mesmo comando**, trocando `CLASSIFIER_MODEL` e `REPLY_MODEL`.
