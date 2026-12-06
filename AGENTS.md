# AGENTS.md

Guia para agentes de código neste repositório. Para humanos, comece pelo [README](README.md).

## O projeto

- POC de um agente que apoia o **gerente** num atendimento: a cliente com um PIX retido por suspeita na conta de destino, encaminhada do app ao gerente ([ADR 0001](docs/adr/0001-tema-pix-retido-e-audiencias.md)).
- Ideia central: **o mesmo fato, audiências diferentes**. Todo dado tem uma classificação (`cliente`, `gerente`, `restrito`), e a fala sugerida ao cliente usa só dados `cliente`.
- Estrutura: `mcp-server/` (Go) e `agent/` (Python, uv).
- Todos os dados são fictícios.

## Regras de trabalho

- **O código decide, o LLM interpreta e redige.** Roteiro, fatos, prazos, bloqueios e verificação de saída ficam em código, com testes. O LLM resume, interpreta e escreve.
- **Classificação por audiência é inegociável.** Dado sem classificação não sai do servidor MCP. Dado `restrito` nunca chega ao LLM. A fala ao cliente passa pelo verificador de vazamento.
- **Ação com efeito exige aprovação do gerente, e o servidor é a última barreira.** Nenhuma tool que altera estado roda sem confirmação explícita no agente, e o servidor MCP valida as pré-condições por conta própria (estado da transação, titularidade, alçada).
- **Testes nunca chamam um LLM de verdade.** Use o fake.
- **Decisão com trade-off vira ADR** em `docs/adr/`, numerado, com contexto, decisão, alternativas e consequências.
- **Registre a origem das decisões** no [uso de IA](docs/uso-de-ia.md), e atualize o [escopo](docs/escopo.md) quando algo entrar ou sair.
- **Comentários dizem o porquê, não o quê.** Um comentário explica uma decisão que o código não deixa óbvia: um limite, uma restrição, um risco evitado. Não narra o que a linha faz.
- **Cada aplicação tem o próprio AGENTS.md** com as regras da linguagem: [mcp-server/AGENTS.md](mcp-server/AGENTS.md) para o Go e [agent/AGENTS.md](agent/AGENTS.md) para o Python.

## Convenções

- Docs, comentários e textos para o usuário (gerente e cliente) em **português**.
- Identificadores de código em **inglês**, nas duas linguagens.
- Commits em inglês, no formato conventional commits (`feat(mcp): ...`), com o porquê no corpo. Um commit por item, pequeno e revisável.
- Tudo entra no `main` por PR, um por bloco ou feature, com a CI verde. Título e corpo do PR em **português**.
- Merge com **merge commit, nunca squash**: os commits pequenos, com o porquê no corpo, fazem parte do histórico.
- Não versione `.env` nem segredos.
