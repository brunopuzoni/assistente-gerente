# AGENTS.md: servidor MCP (Go)

Regras específicas do servidor. As regras gerais do projeto estão no [AGENTS.md da raiz](../AGENTS.md) e continuam valendo. As decisões de stack estão no [ADR 0007](../docs/adr/0007-stack-do-servidor-mcp.md).

## Dependências

- **Biblioteca padrão primeiro.** Uma dependência nova só entra quando a biblioteca padrão não resolve e escrever à mão seria um risco ou um desperdício. A justificativa vai para um ADR.
- Dependências diretas hoje: o SDK de MCP, o `golang-jwt`, o driver `modernc.org/sqlite` e o `jsonschema-go`, a biblioteca de schemas que o próprio SDK usa, importada para acrescentar as restrições do contrato aos schemas das tools. E o SDK do OpenTelemetry com os exportadores OTLP por HTTP e o `logr`, que ele pede para os próprios logs ([ADR 0010](../docs/adr/0010-telemetria-com-opentelemetry.md)). Nada de roteador, framework de logging, `viper` ou `testify`.

## Código

- **Formatação e checagens:** `make mcp-lint` e `make mcp-test` passam antes de todo commit.
- **Erros são valores.** Devolva o erro, não use `panic`. Acrescente contexto ao subir (`fmt.Errorf("buscar cliente %s: %w", id, err)`) e compare com `errors.Is` e `errors.As`.
- **Resultado de negócio não é erro.** "A transação já foi liberada" volta como resultado estruturado. Erro é falha de verdade.
- **`context.Context` é o primeiro parâmetro** de quem faz I/O. Nunca guarde um contexto em struct.
- **Concorrência só quando resolve um problema real**, com um comentário dizendo qual. As tools não criam goroutines.
- **Interfaces pequenas**, com os métodos de que o consumidor precisa.
- **Logs com `slog`**, com chaves estáveis (`tool`, `sub`, `duration_ms`). O token nunca vai para o log.
- **Doc comment** em todo pacote e identificador exportado, começando pelo nome (`// Verifier valida...`). Fora isso, vale a regra da raiz: comentários dizem o porquê.

## Organização

- `cmd/` para os executáveis e `internal/` para o resto. Sem `pkg/`.
- Um pacote por responsabilidade (`auth`, `domain`, `store`, `tools`). Sem pacotes genéricos como `utils` ou `common`.

## Testes

- Pacote `testing`, em tabela, com `t.Run` por caso.
- Tools testadas com um cliente MCP real e SQLite em memória, um banco por teste.
- Nenhum teste depende de rede externa ou do relógio real: use a interface `Clock`.
