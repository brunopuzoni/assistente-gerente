# ADR 0001: Tema da POC — PIX retido e o atendimento que o app não resolve

- **Status:** aceito
- **Data:** 2026-12-05

## Contexto

O case pede uma POC de um agente que apoie o gerente no atendimento a um cliente. O cenário, o problema e o que o agente entrega ficam à nossa escolha. São obrigatórios um servidor MCP em Go, um agente em Python com LLM, fluxos determinísticos e dados fictícios.

O case é do **Inteligência Itubers**, a IA para os funcionários do banco. Para o cliente existe o **IAI** (Inteligência Artificial Itaú), no app. Perguntado sobre o que o gerente pode fazer, o próprio IAI responde que ele ajuda com "orientações sobre produtos, serviços e benefícios", "apoiar decisões" e "indicar os caminhos disponíveis". Sobre conta bloqueada, o IAI responde que "o motivo exato precisa ser confirmado pelo gerente ou em uma agência". Ou seja, existe uma classe de atendimento que o próprio canal automático entrega para um humano. A POC deveria mirar exatamente essa classe. Montar um segundo chat do cliente, agora com o gerente no meio, não acrescenta muito.

Critérios usados para escolher o tema:

1. **Pitch de uma frase**, que qualquer pessoa da banca entende.
2. **Uma tensão real que justifica o fluxo determinístico:** quando o erro custa caro, o LLM não decide sozinho.
3. **Responsible AI que surge do próprio problema**, sem ser um item colado no fim.
4. **Cabe em uma semana** e numa demo de 10 minutos.
5. **Responder por que o cliente procura o gerente** e não o assistente do app.

## Decisão

**Cenário:** cliente pessoa física faz um PIX para um prestador de serviço (o sinal de uma reforma) e a transação fica **retida por suspeita na conta de destino**. No app, a cliente só recebe "em análise". Ela pede para falar com o gerente, que recebe a conversa anterior com o app como contexto (handoff).

**O que o agente entrega ao gerente:**

1. o resumo do handoff: o que a cliente já disse, como ela está e **o que o app já informou** a ela, para o gerente não contradizer nem repetir como novidade (o atendimento pode acontecer horas ou dias depois, porque o gerente atende em horário comercial);
2. os fatos do sistema: o status e o prazo da transação, e a situação da conta da cliente;
3. o contexto que só o gerente pode ver, marcado como "não repassar";
4. uma fala sugerida que tranquiliza com fatos, sem expor terceiros e sem sugerir contornar a retenção, no tom que o banco já usa com o cliente: empatia curta, fatos, próximo passo e ressalvas honestas, sem prometer resultado;
5. apoio à decisão da cliente de **manter ou cancelar** a transação retida;
6. as ações possíveis, executadas só depois da aprovação do gerente.

**A decisão de manter ou cancelar.** Depois de entender a situação, a cliente pergunta: "devo cancelar?". O gerente sabe que o destino tem alertas, mas não pode dizer isso nem usar esse dado para empurrar a decisão. O que ele pode fazer é dar uma orientação genérica de segurança, a mesma que o banco já dá publicamente: conferir os dados do recebedor, desconfiar de urgência e de condições vantajosas demais, confirmar o prestador por um canal independente. **Quem decide é a cliente.** Com isso, o atendimento deixa de ser só "explicar e tranquilizar" e passa a ter uma decisão com consequência, que depende exatamente da fronteira entre o que o gerente sabe e o que pode dizer.

**Conceito central:** o mesmo fato tem audiências diferentes. O servidor MCP classifica cada dado (`cliente`, `gerente`, `restrito`), e o agente garante **em código** que a fala sugerida usa só dados `cliente`. Isso materializa duas restrições reais do domínio:

- **sigilo bancário** (Lei Complementar 105/2001): os dados da conta de destino são de terceiro;
- **dever de não dar ciência** de uma comunicação de operação suspeita a ninguém, nem à pessoa envolvida (Lei 9.613/1998, art. 11).

As regras operacionais do cenário (prazos, estados da retenção, motivos) são **fictícias**, inspiradas no funcionamento do PIX, e não descrevem o processo de nenhuma instituição real.

**Cliente pessoa física.** O medo e a urgência ficam mais humanos, e evitamos a complexidade de empresa (CNPJ, sócios, procuradores).

**Foco em um atendimento de ponta a ponta.** O case fala do atendimento de **um** gerente com **um** cliente. É melhor um fluxo completo, medido e defensável do que três pela metade.

## Alternativas consideradas

| Alternativa | Por que não agora |
|---|---|
| Renegociação de dívidas e saúde financeira | Bom uso de regras determinísticas, mas próximo do que muitas propostas devem fazer, e o problema não explica por que o cliente precisa do gerente |
| Próxima melhor ação na carteira (cross-sell) | Vira um "CRM com LLM", e a pressão de meta comercial é justamente a origem clássica da venda inadequada |
| Recomendação de investimento com suitability | Domínio regulatório traiçoeiro para uma semana, e a parte de conversa fica rasa |
| Explicar uma negação de crédito com contrafactuais | Tecnicamente interessante, mas o escopo é estreito e a demo é menos forte |
| Segundo roteiro: a conta da própria cliente bloqueada de forma preventiva depois do pagamento | É um caso legítimo de gerente (o app encaminha o desbloqueio de conta a ele), mas um segundo roteiro dobraria o escopo. É a primeira evolução. A profundidade desta entrega vem da decisão de manter ou cancelar, dentro do mesmo roteiro |
| Golpe em andamento (a cliente prestes a pagar um golpista) | Ótima história, mas pede acompanhar a conversa ao vivo. Fica como evolução, reaproveitando os dados e as tools deste cenário |
| Cliente PJ pagando fornecedor | O impacto no negócio é forte, mas adiciona entidades e regras sem reforçar a ideia central |
| Fila proativa da carteira (quem contatar hoje) | Boa perspectiva, mas não é "um atendimento". Fica como evolução, priorizada pelo mesmo núcleo de risco |

## Consequências

- O agente precisa de **duas saídas separadas**: o contexto para o gerente e a fala para o cliente. Essa separação, mais o verificador de vazamento, é a peça mais importante e a mais testada.
- O servidor MCP precisa expor a **classificação por audiência** em cada dado, e não só os dados.
- Existem **tools com efeito**: cancelar a transação retida e registrar o atendimento. Elas têm **defesa em camadas**: o agente exige a aprovação do gerente, e o servidor MCP valida as pré-condições por conta própria (a transação ainda está retida, o pedido é da titular, a alçada permite). Se o agente errar, o servidor recusa.
- A transação tem uma **máquina de estados** no servidor (`retida → liberada | cancelada | devolvida`). Só transições válidas são aceitas.
- O handoff do app é simulado com uma conversa fictícia. A POC não supõe nada sobre como os produtos reais do banco se integram.
- A conta bloqueada, o golpe em andamento e a fila proativa ficam registrados em [escopo](../escopo.md) como evolução.
