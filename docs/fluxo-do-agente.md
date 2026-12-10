# Fluxo do agente

O atendimento é um grafo do LangGraph ([ADR 0005](adr/0005-agente-com-langgraph-sem-langchain.md)). O diagrama abaixo é gerado do grafo compilado, e um teste do agente (`tests/test_diagram.py`) falha se ele ficar diferente do código.

```mermaid
graph TD;
	__start__ --> start_round;
	answer_question --> check_reply;
	approve -.-> __end__;
	approve -.-> act;
	classify -.-> __end__;
	classify -.-> answer_question;
	classify -.-> ask_rephrase;
	classify -.-> fetch_guidance;
	draft_reply --> check_reply;
	fetch_guidance -.-> draft_reply;
	fetch_guidance -.-> propose_cancel;
	fetch_guidance -.-> third_party_reply;
	load_case -.-> __end__;
	load_case -.-> classify;
	load_case -.-> propose_record;
	load_case -.-> summarize_handoff;
	propose_cancel -.-> __end__;
	propose_cancel -.-> approve;
	propose_record --> approve;
	start_round --> load_case;
	act --> __end__;
	ask_rephrase --> __end__;
	check_reply --> __end__;
	summarize_handoff --> __end__;
	third_party_reply --> __end__;
```

Setas contínuas são fixas. Setas tracejadas são condicionais: o roteador escolhe uma delas pelo estado.

## Rodadas

Cada chamada ao grafo é uma **rodada**, e o grafo termina ao fim dela. O checkpointer guarda o estado entre as rodadas, com o id do caso como `thread_id`. Há três tipos de rodada:

- **Abertura**, sem fala: carrega o caso, resume a conversa da cliente com o app e termina. O gerente lê os fatos e o resumo. O `/fatos` do CLI roda essa mesma rodada para reler a transação; o resumo sai uma vez, e só volta a ser pedido se a abertura ficou sem ele.
- **Fala do gerente**: o que a cliente perguntou ou pediu, numa frase. Vai para `classify`.
- **Encerramento**: o desfecho e as notas. Vai direto para `propose_record`, sem LLM. Depois de um cancelamento, o CLI e a tela sugerem encerrar, com o desfecho "pagamento cancelado" já marcado. É só uma sugestão da interface: o encerramento continua sendo pedido pelo gerente, com as notas dele e uma aprovação à parte, porque a conversa ainda segue depois do cancelamento.

Num caso encerrado, toda rodada só lê os fatos: nenhuma fala sugerida e nenhuma proposta.

## Nós

| Nó | O que faz | LLM | Efeito no banco |
|---|---|---|---|
| `start_round` | Zera a saída da rodada anterior, para uma fala velha não reaparecer | não | não |
| `load_case` | Carrega a cliente uma vez, relê o caso e a transação em toda rodada e avisa o gerente quando a situação da transação mudou desde a rodada anterior | não | não (só leitura) |
| `summarize_handoff` | Na abertura de um caso aberto, resume a conversa com o app em duas listas: o que a cliente disse e o que o app já informou. Recebe só a conversa, que a cliente já viu | sim | não |
| `classify` | Classifica a intenção da fala | sim | não |
| `fetch_guidance` | Nas intenções conhecidas, faz a consulta fixa da intenção à base de conhecimento (`search_guidance`) | não | não (só leitura) |
| `draft_reply` | Pede a fala sugerida, só com as seções `for_customer`, incluindo os trechos da base, e separa as citações do texto | sim | não |
| `answer_question` | Passo com autonomia limitada: o LLM decide se lê os pagamentos recentes da cliente ou busca na base antes de redigir a fala, com no máximo três leituras | sim | não (só leitura) |
| `check_reply` | Barra a fala que cite um termo da suspeita, um dado do gerente ou um trecho que não veio de um `for_customer` desta rodada, e põe no lugar uma fala segura montada em código | não | não |
| `third_party_reply` | Resposta fixa sobre o terceiro, sem citar o destino | não | não |
| `ask_rephrase` | Pede ao gerente para reformular | não | não |
| `propose_cancel` | Se a transação ainda está retida, propõe o cancelamento e dá a orientação de segurança | não | não |
| `propose_record` | Propõe o registro do desfecho | não | não |
| `approve` | Pausa o grafo (`interrupt`) até o gerente aprovar ou descartar | não | não |
| `act` | Executa a ação aprovada, com a chave de idempotência da proposta | não | sim |

## Garantias

- **Nenhum efeito sem aprovação.** Só um `True` explícito na retomada aprova. O `act` confere a aprovação de novo, e o servidor ainda valida as pré-condições na escrita.
- **Uma ação, um efeito.** A chave de idempotência nasce com a proposta, antes da pausa. Retomar depois de uma queda repete a mesma chave, e o servidor não executa duas vezes.
- **Aprovação velha não executa.** Uma rodada nova zera a proposta pendente. Por isso o atendimento (`attendance.py`, que o CLI usa) recusa rodadas novas enquanto houver proposta sem resposta ou ação aprovada sem resposta do banco: o gerente aprova, recusa ou retoma antes. A abertura também é uma rodada nova: ao reabrir um caso com ação caída, o CLI mostra os fatos do checkpoint e o aviso, sem rodar a abertura. O CLI pergunta a aprovação pendente antes de qualquer fala.
- **O checkpoint não diz de quem é o caso.** Ele é gravado por caso, não por gerente. Antes de mostrar qualquer coisa dele (a proposta pendente, a ação caída, os fatos), o atendimento pede o handoff ao servidor, que confere a carteira com o token de quem pede. Um caso de outra carteira responde igual a um que não existe, como no servidor.
- **O LLM só vê o que pode ser dito à cliente**, e a fala dele passa pelo verificador antes de chegar ao gerente.
- **O passo com autonomia só lê, e só da cliente do caso.** O modelo vê duas tools: a leitura dos pagamentos recentes e a busca na base de conhecimento. O id da cliente fica no código, os resultados voltam só com as seções `for_customer` e o verificador confere a fala contra as seções do gerente de tudo o que foi lido. As tools com efeito nunca ficam ao alcance do modelo.
- **Toda citação é conferida em código.** A fala cita o id de cada trecho da base que usa. O verificador aceita só ids de trechos `for_customer` recuperados na mesma rodada: um trecho do gerente, um id inventado ou um id de uma rodada anterior reprovam a fala, como um vazamento. Os marcadores saem do texto, porque a fala é dita em voz alta, e as fontes aparecem ao gerente abaixo dela.
- **O conhecimento do gerente vai para o briefing, não para a fala.** Os trechos `for_manager` nunca entram no prompt. O CLI os mostra ao gerente depois da fala, separados dos trechos que podem ser ditos à cliente.
- **O caso encerrado na outra interface trava esta.** O CLI e a tela dividem o checkpoint, e o caso pode ser encerrado numa enquanto a outra o mostra aberto. Toda rodada relê a situação do caso no servidor, e a rodada num caso encerrado só lê os fatos: a interface trava a conversa e mostra o caso como encerrado.
- **Uma mudança na transação aparece em código.** Se o antifraude liberar a transação no meio do atendimento, a rodada seguinte traz um aviso fixo ao gerente, com ou sem LLM. O prompt da fala separa a situação de agora da conversa do app, que é anterior.
- **O gerente nunca fica sem a conversa com o app.** Na abertura, ela vem resumida, e o `/conversa` mostra a conversa inteira. Sem resumo, porque o modelo não respondeu, o CLI mostra a conversa inteira no lugar dele.
- **Sem LLM, o atendimento segue.** Cada etapa de LLM tem um aviso fixo para quando o modelo não responde.

## Atualizar o diagrama

```bash
cd agent && uv run python -m assistant.graph
```

O comando imprime o Mermaid do grafo atual, que substitui o bloco acima.
