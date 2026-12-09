# ADR 0012: Máscara de dados pessoais na conversa da cliente com o app

- **Status:** aceito
- **Data:** 2026-12-09

## Contexto

A classificação por audiência ([ADR 0001](0001-tema-pix-retido-e-audiencias.md)) decide o que o **banco** diz: cada fato sai do servidor marcado como `cliente`, `gerente` ou `restrito`, e o `restrito` nunca chega ao LLM. A conversa da cliente com o app é audiência `cliente`, porque ela escreveu ou leu cada mensagem. Isso basta para a fala sugerida não revelar nada a ela, mas não diz nada sobre o que vai ao provedor do modelo.

A conversa é texto livre, e o que a cliente digita escapa da classificação. Num atendimento real, ela pode escrever o CPF, o número do cartão, a conta, o telefone ou, num caso de golpe, o código que "o rapaz do banco" pediu. Essa conversa vai ao LLM no resumo do handoff, na fala sugerida e na resposta às perguntas abertas ([ADR 0006](0006-llm-por-etapa-atras-de-interfaces.md)).

## Decisão

**O servidor MCP mascara, na conversa, os dados pessoais de formato reconhecível antes de devolvê-la.** O pacote `redact` troca cada ocorrência por um marcador que diz o que havia ali:

| Dado | Marcador | Como reconhece |
|---|---|---|
| Código, senha, token, PIN | `[CÓDIGO]` | 4 a 8 dígitos logo depois da palavra |
| Agência e conta | `[CONTA]` | o número logo depois da palavra |
| E-mail | `[E-MAIL]` | o formato |
| Chave PIX aleatória | `[CHAVE PIX]` | o formato de UUID |
| CNPJ, CPF | `[CNPJ]`, `[CPF]` | 14 e 11 dígitos, com ou sem pontuação |
| Cartão | `[CARTÃO]` | 13 a 19 dígitos, com ou sem separadores |
| Telefone | `[TELEFONE]` | celular ou fixo, com ou sem DDD e +55 |

**No servidor, não no agente.** É a mesma regra da classificação: o servidor é a barreira, e o dado que não sai dele não depende de nenhum cliente fazer a coisa certa.

**O marcador, não o apagamento.** Saber que a cliente passou um código é o que importa para o gerente e para o LLM: num caso de golpe, é o sinal mais forte da conversa.

**O código e a conta só junto da palavra.** Sem ela, um número curto é valor, prazo ou horário ("R$ 3.500", "72 horas", "das 9h às 18h"), e mascarar isso estragaria o resumo e a fala.

## Alternativas consideradas

| Alternativa | Por que não |
|---|---|
| Mascarar no agente, antes do prompt | Funciona, mas cada cliente do servidor teria de lembrar. Contraria a regra de que o servidor é a barreira |
| Pedir ao LLM que ignore dados pessoais | O dado já chegou ao provedor: a instrução não desfaz o envio |
| Um modelo de NER para nomes e endereços | Pega o que não tem formato, mas é mais um modelo, com acerto a medir, para dados fictícios. Fica para o DLP de produção |
| Entregar a conversa original ao gerente numa seção `restrito` | O gerente veria o dado digitado, mas a conversa original passaria a circular pelo agente e pelo checkpoint. O gerente já tem os dados da cliente no cadastro |

## Consequências

- **O gerente também vê a conversa mascarada** no CLI, porque ela vem do mesmo campo. O que ele precisa da cliente está no cadastro.
- **Nome, endereço e contexto pessoal passam.** A máscara cobre só o que tem formato. Em produção, isso fica para um DLP corporativo antes do servidor, e para o contrato com o provedor: retenção zero, sem uso para treino e região definida, ou o modelo rodando na nuvem do próprio banco.
- **Padrão por regex erra nas bordas.** Um número de 11 dígitos é marcado como CPF mesmo que seja um celular sem formatação, e um valor de 8 dígitos sem separador vira telefone. Os testes fixam os casos comuns dos dois lados: o que deve virar marcador e o texto do atendimento que deve sair intacto.
- **Só a conversa é mascarada.** Os outros campos que vão ao LLM são dados estruturados do banco, já classificados e minimizados na origem.
