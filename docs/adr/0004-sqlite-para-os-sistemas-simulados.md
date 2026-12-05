# ADR 0004: SQLite como armazenamento dos sistemas simulados

- **Status:** aceito. Substitui o [ADR 0002](0002-dados-em-memoria-atras-de-interfaces.md)
- **Data:** 2026-12-05

## Contexto

O [ADR 0002](0002-dados-em-memoria-atras-de-interfaces.md) escolheu dados em memória, carregados de fixtures JSON, com as escritas protegidas por um `sync.Mutex`. Ao detalhar as ações com efeito, apareceram três problemas que essa escolha não resolve:

1. **O estado da transação muda por mais de um ator.** O gerente pode pedir o cancelamento, mas o sistema antifraude também pode concluir a análise e liberar a transação a qualquer momento. O gerente decide com base em dados lidos minutos antes, no briefing. No momento da ação, a transação pode já estar `liberada`. A regra "só cancele se ainda estiver retida" precisa ser verificada **no instante da escrita**, e não no da leitura.
2. **Agentes repetem chamadas.** Timeout, retry do cliente ou um clique duplo na aprovação podem fazer a mesma ação chegar duas vezes. Uma ação com efeito não pode acontecer duas vezes.
3. **Os testes não exercitariam a camada de dados real**, porque mapas em memória e "banco" seriam o mesmo código de brinquedo.

O mutex garante exclusão mútua dentro de um processo, mas não expressa a condição de estado nem deduplica uma repetição.

## Decisão

- **SQLite**, com o driver `modernc.org/sqlite` (Go puro, sem CGO) e `database/sql`. O SQL é escrito à mão e mantido portável, sem recursos específicos do SQLite.
- **Migrações em arquivos `.sql`**, embutidos no binário (`go:embed`) e aplicados na subida do servidor.
- **Seed fictício com datas relativas ao momento do reset.** Um comando de reset apaga o banco, aplica as migrações e semeia os dados, e a transação aparece retida "há 26 horas" em qualquer dia de demo. O seed usa a interface `Clock`, e os testes usam um relógio fixo.
- **Transições de estado como atualização condicional:** `UPDATE ... SET status = 'cancelada' WHERE id = ? AND status = 'retida'`. Se nenhuma linha muda, o estado já era outro, e a tool devolve o estado atual em vez de um erro genérico. A máquina de estados continua no domínio (quais transições existem). O banco garante que a transição parte do estado esperado.
- **Ações com efeito recebem uma chave de idempotência**, gravada numa coluna `UNIQUE`. Uma repetição devolve o resultado da primeira execução.
- **Auditoria como tabela append-only:** quem, o quê, quando e o resultado.
- **Modo WAL e `busy_timeout`** configurados na conexão. O SQLite aceita um escritor por vez, e assim leituras não bloqueiam escritas nem falham por concorrência.
- **Continua como no ADR 0002:** uma interface Go por sistema simulado. As tools falam com as interfaces, e a implementação SQLite fica atrás delas.
- **Testes** usam SQLite em memória, um banco por teste, com o mesmo SQL de produção.

## Alternativas consideradas

| Alternativa | Por que não |
|---|---|
| Memória com fixtures JSON ([ADR 0002](0002-dados-em-memoria-atras-de-interfaces.md)) | Não verifica o estado no instante da escrita, não deduplica repetições de forma natural, e os testes não exercitam SQL |
| Postgres no Docker Compose | Suportaria várias réplicas do servidor de verdade, mas acrescenta um serviço, testes mais lentos e mais uma peça para falhar na demo. Como o banco representa os sistemas simulados, e não a arquitetura do MCP, o realismo extra pesa pouco. Para trocar, bastaria mudar o driver e ajustar o dialeto das migrações |
| `sqlc` (código Go tipado gerado do SQL) | Vale a pena com muitas consultas. Aqui são poucas, e SQL à mão é mais fácil de ler e explicar |

## Consequências

- **O estado persiste entre reinícios.** Antes da demo, é preciso rodar o reset explícito (alvo no Makefile).
- **O conflito pode ser mostrado na demo:** um comando de desenvolvimento simula o antifraude liberando a transação no meio da conversa. O cancelamento falha com o estado real, e o agente adapta a orientação.
- **Em produção**, as interfaces viram clientes HTTP dos sistemas de origem. São eles que garantem as transições, e o MCP repassa a chave de idempotência.
- Uma réplica do servidor por arquivo de banco. Várias réplicas exigiriam um banco compartilhado, como na alternativa Postgres.
