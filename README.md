# Assistente do Gerente

Prova de conceito de um agente de IA que apoia o **gerente** de um banco fictício durante o atendimento a um cliente. O agente prepara o gerente para conversas em que o humano faz diferença: entrega o contexto, os fatos do sistema, o que pode e o que não pode ser dito, e uma sugestão de fala. Quem conversa com o cliente e decide é sempre o gerente.

> Case técnico. Todos os dados são fictícios.

## O problema

O cliente tem dois caminhos: o assistente de IA do app, que atende sozinho, ou o gerente, uma pessoa. Muitas dúvidas se resolvem no app. Algumas não, e são essas que chegam ao gerente:

- **a resposta depende de informação que o app não pode dar** ao cliente;
- **há urgência e medo**, e o cliente quer falar com alguém de confiança;
- **é preciso julgamento humano** sobre o próximo passo.

O primeiro cenário da POC junta os três. A cliente fez um PIX para um prestador de serviço e a transação ficou **retida por suspeita na conta de destino**. No app, ela só consegue ouvir que a transação está "em análise". Ela pede para falar com o gerente e chega com perguntas difíceis: *"Perdi o dinheiro? Minha conta vai ser bloqueada? Esse prestador é golpista?"*

O gerente precisa tranquilizá-la **com fatos**, sem revelar dados de terceiros (sigilo bancário) e sem dizer nada que avise um possível investigado. Em seguida vem a pergunta mais difícil: *"Então, devo cancelar?"*. O gerente sabe mais do que pode dizer, e quem decide é a cliente. O agente existe para que ele conduza essa conversa bem e rápido.

## A ideia central: o mesmo fato, audiências diferentes

Cada dado que o servidor MCP devolve vem classificado pela audiência que pode vê-lo:

| Classificação | Quem vê | Exemplo |
|---|---|---|
| `cliente` | cliente e gerente | "A transação está retida para análise; a sua conta não tem restrição" |
| `gerente` | só o gerente, para entender o caso | "A conta de destino tem alertas de fraude" |
| `restrito` | ninguém no atendimento | o que nem o gerente pode saber |

O agente usa tudo o que o gerente pode ver para montar o contexto, mas redige a fala sugerida **só com dados `cliente`**. Um verificador em código confere que nada de fora vazou. Essa regra não depende do LLM obedecer a um prompt.

## Arquitetura (planejada)

- **Servidor MCP em Go:** os "sistemas do banco", com dados fictícios, cálculos de domínio e a classificação por audiência.
- **Agente em Python:** um fluxo determinístico em etapas. O código escolhe o roteiro, monta os fatos, aplica os bloqueios e verifica a saída. O LLM resume, interpreta e redige.
- **Gerente no controle, servidor como última barreira:** toda ação com efeito, como cancelar a transação retida, exige a aprovação explícita do gerente. O servidor ainda valida as pré-condições por conta própria.

O detalhamento entra nos ADRs conforme o código for chegando.

## Como rodar

Requer Go 1.27 e, para o `make mcp-lint`, o [golangci-lint](https://golangci-lint.run) v2. Rode `make` para ver todos os alvos.

```bash
make dev-keys                     # par de chaves Ed25519 em .dev/ (uma vez)
make db-reset                     # banco SQLite em .dev/ com o caso da demo
make mcp-run                      # servidor MCP em http://localhost:8080/mcp
export MCP_TOKEN=$(make dev-token SUB=G001)
```

O `/mcp` exige `Authorization: Bearer $MCP_TOKEN`. O token vale 30 minutos e é emitido pelo `devtoken`, um emissor **só para desenvolvimento** que faz o papel do provedor de identidade ([ADR 0003](docs/adr/0003-autenticacao-jwt-e-autorizacao-no-servidor.md)).

A CI roda em todo PR as mesmas checagens do `make mcp-lint` e do `make mcp-test`.

## Documentação

- [Decisões de arquitetura (ADRs)](docs/adr/)
- [Escopo: o que foi feito, o que ficou de fora e ideias futuras](docs/escopo.md)
- [Uso de IA no desenvolvimento](docs/uso-de-ia.md)
