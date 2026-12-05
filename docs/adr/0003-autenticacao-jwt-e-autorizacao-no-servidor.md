# ADR 0003: Autenticação do gerente por JWT e autorização no servidor MCP

- **Status:** aceito. O item sobre stdio foi substituído pelo [ADR 0007](0007-stack-do-servidor-mcp.md): o servidor expõe só Streamable HTTP
- **Data:** 2026-12-05

## Contexto

O agente age **em nome do gerente**. O servidor MCP precisa saber quem está chamando para garantir que:

- o gerente só acesse clientes da **própria carteira**;
- ele veja só as **audiências permitidas** ao seu papel (`cliente` e `gerente`, nunca `restrito`);
- as ações com efeito respeitem a **alçada** dele;
- toda chamada fique **auditável** por gerente.

E há uma restrição: o LLM nunca pode ver nem manipular a credencial. Se a autorização dependesse do agente, ela estaria no mesmo processo em que o LLM decide o que fazer.

## Decisão

- **Transporte Streamable HTTP com Bearer token**, usando o middleware do SDK oficial de MCP para Go (`auth.RequireBearerToken`) com um verificador próprio. A identidade validada chega aos handlers das tools pela própria requisição.
- **JWT assinado com Ed25519 (EdDSA)** por um emissor de desenvolvimento: um comando `devtoken` que faz o papel do provedor de identidade. O servidor tem **só a chave pública**, então ele valida tokens, mas não consegue emitir.
- **O que o servidor valida:** assinatura, `iss`, `aud` (precisa ser o próprio servidor MCP, para que um token emitido para outro serviço não seja aceito aqui), `exp` curto, `sub` (o id do gerente) e `role`.
- **O token diz quem é, o servidor decide o que ele pode.** Carteira e alçada vêm do cadastro, que é a fonte de verdade do servidor, e não de claims no token. Uma mudança de carteira vale na hora, e o token continua pequeno.
- **Cliente fora da carteira recebe a mesma resposta de cliente inexistente.** O servidor não confirma a existência de um cliente para quem não pode vê-lo.
- **O papel define as audiências visíveis.** O gerente vê `cliente` e `gerente`. O `restrito` não sai do servidor para nenhum papel de atendimento.
- **stdio usa o mesmo verificador.** Para desenvolvimento e para o MCP Inspector, o token vem de uma variável de ambiente e passa pela mesma validação. Não existe caminho sem autenticação.
- **O agente só repassa o token.** Na POC, ele recebe o token do gerente por variável de ambiente e o envia em toda chamada. O agente não toma decisão de autorização, e o token nunca entra em prompt nem em log.
- **Auditoria:** toda chamada de tool registra o `sub` do gerente.

## Fora do escopo (o que faltaria em produção)

- **Servidor de autorização OAuth 2.1 real:** login com PKCE, metadata do recurso protegido (RFC 9728) e do servidor de autorização, refresh e revogação.
- **Rotação de chaves** via JWKS, em vez de uma chave pública fixa.
- **Token exchange (RFC 8693)** se o MCP chamasse as APIs reais em nome do gerente. Repassar o token do gerente adiante seria *token passthrough*, que a especificação do MCP proíbe.
- **mTLS** entre o agente e o servidor.

## Alternativas consideradas

| Alternativa | Por que não |
|---|---|
| Sem autenticação | O servidor não teria como aplicar a carteira, e a autorização ficaria no agente, junto com o LLM |
| API key estática | Identifica o cliente da API (o agente), não o gerente |
| JWT com HS256 e segredo compartilhado | Quem valida também consegue emitir tokens |
| OAuth completo com um IdP (ex.: Keycloak) no Docker Compose | Mostraria mais protocolo, mas custaria cerca de um dia e não mudaria a lógica de autorização do servidor, que é o que importa aqui |

## Consequências

- Toda tool recebe a identidade do gerente e aplica carteira, audiência e alçada **antes** de devolver dados ou executar uma ação. É a "última barreira" do [ADR 0001](0001-tema-pix-retido-e-audiencias.md).
- A demo precisa de um passo para gerar o token do gerente (`devtoken`), que fica documentado no README.
- O emissor de desenvolvimento é marcado como **só para desenvolvimento**. Trocá-lo por um IdP real não muda o servidor: a chave pública passa a vir de um JWKS.
