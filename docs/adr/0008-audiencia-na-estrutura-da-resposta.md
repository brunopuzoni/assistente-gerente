# ADR 0008: Audiência na estrutura da resposta das tools

- **Status:** aceito
- **Data:** 2026-12-06

## Contexto

O [ADR 0001](0001-tema-pix-retido-e-audiencias.md) define que todo dado tem uma audiência (`cliente`, `gerente`, `restrito`) e que a fala sugerida à cliente usa só dados `cliente`. O AGENTS.md transforma isso em regra: dado sem classificação não sai do servidor MCP, e dado `restrito` nunca chega ao LLM.

Falta decidir como a classificação viaja na resposta das tools. A forma precisa:

1. garantir que um dado `restrito` não saia do servidor, mesmo que alguém esqueça de filtrar;
2. impedir que um campo novo saia sem classificação;
3. deixar o agente separar, em código, o que vai para a fala e o que vai para o briefing;
4. permitir que o mesmo fato tenha redações diferentes por audiência: para a cliente, a transação está "Em análise"; para o gerente, está retida por alertas na conta de destino.

## Decisão

**Toda resposta de leitura tem três partes:** o `id` opaco do recurso, a seção `for_customer` (audiência `cliente`) e a seção `for_manager` (audiência `gerente`). O formato completo está no [contrato das tools](../contrato-das-tools.md).

- **Não existe seção para `restrito`.** As structs de saída não têm onde colocar esse dado, então ele não sai do servidor por construção, e não por um filtro que precisa funcionar a cada chamada.
- **Um campo novo precisa entrar numa das seções.** A classificação vem com a definição do campo e é revisada no mesmo diff.
- **O servidor redige a versão de cada audiência** quando o mesmo fato aparece nas duas, como o status da transação. Essa tradução é uma regra em código, e não um texto do LLM.
- **O dado `restrito` é a fonte dessas versões.** Os alertas da conta de destino ficam no servidor, e é deles que o servidor deriva o motivo da retenção para o gerente e o status para a cliente. Ele existe no banco porque os sistemas reais o têm, e porque, sem ele, a garantia de que nada restrito sai não teria o que provar.
- **O agente usa as seções como fronteira:** a fala sugerida é redigida só com `for_customer`. O briefing usa as duas, e o verificador de vazamento usa `for_manager` como referência do que não pode aparecer na fala.

## Alternativas consideradas

| Alternativa | Por que não |
|---|---|
| Rótulo de audiência em cada campo (`{"valor": ..., "audiencia": "gerente"}`) | Expressa a mesma informação, mas a resposta fica verbosa, e o dado `restrito` só fica de fora se um filtro rodar antes de serializar. Um esquecimento vaza o dado |
| Uma tool por audiência (`get_payment_for_customer`, `get_payment_for_manager`) | Dobra o número de tools e espalha o mesmo fato por dois lugares, que podem divergir |
| Classificação só na descrição da tool, para o LLM saber o que pode dizer | Depende do modelo obedecer. A fronteira precisa estar em código |

## Consequências

- O teste que prova a regra é simples: ele lê do banco todos os valores restritos do seed e confere que nenhuma resposta de tool os contém.
- Os ids ficam fora das seções. Eles são opacos, não carregam informação de negócio e são tratados como `gerente`.
- As structs de saída ficam um nível mais fundas, e um fato que aparece nas duas audiências tem duas redações para manter. O custo é pequeno, e a separação fica visível em toda resposta, inclusive na demo.
