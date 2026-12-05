# ADR 0007: Stack do servidor MCP em Go

- **Status:** aceito. Substitui o item sobre stdio do [ADR 0003](0003-autenticacao-jwt-e-autorizacao-no-servidor.md)
- **Data:** 2026-12-05

## Contexto

O servidor MCP expõe as tools do atendimento, aplica a autenticação e a autorização do [ADR 0003](0003-autenticacao-jwt-e-autorizacao-no-servidor.md) e guarda os sistemas simulados em SQLite ([ADR 0004](0004-sqlite-para-os-sistemas-simulados.md)). Falta decidir as bibliotecas, o transporte e a organização do código.

O critério é o mesmo do resto do projeto: um código que se explica linha a linha. A biblioteca padrão de Go entra onde ela basta. Uma dependência só entra onde escrever à mão seria um risco ou um desperdício.

## Decisão

**Go 1.27**, num módulo próprio em `mcp-server/`.

**SDK oficial de MCP** (`github.com/modelcontextprotocol/go-sdk`, v1.9.0):
- as tools são registradas com `mcp.AddTool` sobre structs de entrada e saída. O SDK deriva o `inputSchema` e o `outputSchema` dessas structs e devolve `structuredContent`;
- o middleware `auth.RequireBearerToken` recebe o nosso verificador de JWT, e a identidade validada chega a cada tool pela requisição;
- é a implementação de referência da especificação, com compromisso de compatibilidade na v1.

**Só Streamable HTTP, sem estado de sessão no servidor** (`Stateless: true`). É o caminho do agente, e o MCP Inspector e outros clientes MCP também se conectam por HTTP com Bearer token. O servidor expõe um único caminho de entrada, sempre autenticado.

**HTTP com a biblioteca padrão:** `net/http` e o `ServeMux` nativo, com `/mcp` e `/healthz`. Desligamento gracioso com `signal.NotifyContext` e `http.Server.Shutdown`, para que as requisições em andamento terminem antes de o processo sair.

**JWT com `github.com/golang-jwt/jwt/v5`.** Ele valida EdDSA e tem as opções que o ADR 0003 exige: `WithIssuer`, `WithAudience`, `WithExpirationRequired` e `WithValidMethods`. A última fixa o algoritmo aceito e fecha o ataque de troca de algoritmo no cabeçalho do token.

**Logs com `log/slog`**, em JSON, no stderr. O mesmo logger é passado ao SDK.

**Telemetria por tool num middleware do SDK** (`AddReceivingMiddleware`): tool, `sub` do gerente, duração e resultado, num único lugar em vez de espalhada pelos handlers. O token nunca entra no log.

**Resultado de negócio não é erro.** "A transação já foi liberada" volta como resultado estruturado com o estado atual ([ADR 0004](0004-sqlite-para-os-sistemas-simulados.md)). Um erro devolvido pelo handler fica reservado para falha de verdade, e o SDK o transforma num resultado com `IsError`.

**Configuração** por variáveis de ambiente e `flag`.

**Testes** com o pacote `testing`, em tabela. As tools são testadas de ponta a ponta com um cliente MCP real ligado ao servidor pelo transporte em memória do SDK, e com SQLite em memória.

**Qualidade:** `gofmt`, `go vet`, `go test -race` e `golangci-lint` na CI.

**Organização:**

```
mcp-server/
  cmd/mcp-server/   o servidor
  cmd/devtoken/     emissor de tokens, só para desenvolvimento
  cmd/devdb/        reset do banco e simulação do antifraude liberando a transação
  internal/auth/    verificação do JWT e identidade do gerente
  internal/domain/  entidades, máquina de estados e classificação por audiência
  internal/store/   interfaces dos sistemas simulados e implementação SQLite
  internal/tools/   handlers das tools MCP
```

Não há `pkg/`: nada aqui é biblioteca para terceiros, e `internal/` impede que o código seja importado de fora do módulo.

## Alternativas consideradas

| Alternativa | Por que não |
|---|---|
| `mark3labs/mcp-go` | Mais exemplos e pacotes prontos (tracing, utilitários de teste), mas o SDK oficial já traz a autenticação por Bearer token e os schemas derivados das structs, que são o centro deste servidor |
| stdio além de HTTP | Facilita o desenvolvimento local, mas exigiria um segundo caminho de autenticação (o token vindo de uma variável de ambiente) e dois transportes para testar. Nenhum cliente desta POC precisa dele |
| Roteador HTTP (`chi`, `gin`) | Dois endpoints não pedem um roteador |
| `lestrrat-go/jwx` | JOSE completo, com JWKS. É o caminho quando houver rotação de chaves, mas com uma chave pública fixa não traz ganho |
| JWT validado à mão | Código de segurança não deve ser escrito do zero quando há uma biblioteca madura |
| `zap` ou `zerolog` | Desempenho que o servidor não precisa. O `slog` é da biblioteca padrão |
| `viper` para configuração | Pesado para meia dúzia de opções |
| `testify` | O pacote `testing` basta. O `go-cmp` entra se comparar structs ficar verboso |

## Consequências

- Três dependências diretas: o SDK de MCP, o `golang-jwt` e o driver `modernc.org/sqlite`.
- Para inspecionar as tools à mão, o MCP Inspector aponta para a URL do servidor com um token gerado pelo `devtoken`.
- A única concorrência do servidor é a do próprio `net/http`, uma goroutine por requisição. O código das tools não cria goroutines.
