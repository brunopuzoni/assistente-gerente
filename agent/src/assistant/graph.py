"""O fluxo do atendimento como grafo do LangGraph (ADR 0005).

Cada invoke é uma rodada: a abertura do caso, uma fala do gerente ou um
pedido de encerramento. O grafo termina ao fim da rodada, e o checkpointer
guarda o estado entre elas, com thread_id = case_id. O interrupt() fica só
para a aprovação de uma ação com efeito.
"""

import functools
import inspect
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Protocol, cast

import aiosqlite
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from assistant import nodes, telemetry
from assistant.contract import CaseID
from assistant.llm import Intent
from assistant.nodes import Deps
from assistant.state import CaseState, CloseRequest, checkpoint_serializer

type CaseGraph = CompiledStateGraph[CaseState, Deps, CaseState, CaseState]

INTENT_ROUTES: dict[Intent, str] = {
    "deadline_question": "draft_reply",
    "account_question": "draft_reply",
    "third_party_question": "third_party_reply",
    "cancel_request": "propose_cancel",
    "open_question": "answer_question",
    "other": "ask_rephrase",
}


def route_round(state: CaseState) -> str:
    """Uma rodada sem fala é a abertura, ou o /fatos: o gerente lê os fatos carregados.

    Num caso encerrado, toda rodada só lê os fatos: nenhuma fala nem proposta
    nova. O resumo da conversa com o app sai uma vez, num caso aberto. Se o
    LLM falhou na abertura, a próxima rodada vazia tenta de novo.
    """
    if state["handoff"].for_manager.status == "closed":
        return END
    if state.get("close") is not None:
        return "propose_record"
    if state.get("utterance"):
        return "classify"
    if state.get("summary") is None:
        return "summarize_handoff"
    return END


def route_by_intent(state: CaseState) -> str:
    """Sem intenção, o classificador falhou e o aviso já está no estado.

    As intenções conhecidas passam antes pela consulta fixa à base.
    """
    intent = state.get("intent")
    if intent is None:
        return END
    return "fetch_guidance" if intent in nodes.GUIDANCE_QUERIES else INTENT_ROUTES[intent]


def route_after_guidance(state: CaseState) -> str:
    intent = state.get("intent")
    if intent is None:
        raise nodes.GraphStateError("fetch_guidance sem intenção")
    return INTENT_ROUTES[intent]


def route_proposal(state: CaseState) -> str:
    return "approve" if state.get("proposal") is not None else END


def route_approval(state: CaseState) -> str:
    return "act" if state.get("approved") is True else END


def build_graph(checkpointer: BaseCheckpointSaver[str]) -> CaseGraph:
    g = StateGraph(CaseState, context_schema=Deps)
    g.add_node("start_round", _traced("start_round", nodes.start_round))
    g.add_node("load_case", _traced("load_case", _with_deps(nodes.load_case)))
    g.add_node("summarize_handoff", _traced("summarize_handoff", _with_deps(nodes.summarize_handoff)))
    g.add_node("classify", _traced("classify", _with_deps(nodes.classify)))
    g.add_node("fetch_guidance", _traced("fetch_guidance", _with_deps(nodes.fetch_guidance)))
    g.add_node("draft_reply", _traced("draft_reply", _with_deps(nodes.draft_reply)))
    g.add_node("answer_question", _traced("answer_question", _with_deps(nodes.answer_question)))
    g.add_node("check_reply", _traced("check_reply", nodes.check_reply))
    g.add_node("third_party_reply", _traced("third_party_reply", nodes.third_party_reply))
    g.add_node("ask_rephrase", _traced("ask_rephrase", nodes.ask_rephrase))
    g.add_node("propose_cancel", _traced("propose_cancel", nodes.propose_cancel))
    g.add_node("propose_record", _traced("propose_record", nodes.propose_record))
    g.add_node("approve", _traced("approve", nodes.approve))
    g.add_node("act", _traced("act", _with_deps(nodes.act)))

    g.add_edge(START, "start_round")
    g.add_edge("start_round", "load_case")
    g.add_conditional_edges("load_case", route_round, ["summarize_handoff", "classify", "propose_record", END])
    g.add_edge("summarize_handoff", END)
    direct = sorted({route for intent, route in INTENT_ROUTES.items() if intent not in nodes.GUIDANCE_QUERIES})
    g.add_conditional_edges("classify", route_by_intent, [*direct, "fetch_guidance", END])
    after_guidance = sorted({INTENT_ROUTES[intent] for intent in nodes.GUIDANCE_QUERIES})
    g.add_conditional_edges("fetch_guidance", route_after_guidance, after_guidance)
    g.add_edge("draft_reply", "check_reply")
    g.add_edge("answer_question", "check_reply")
    g.add_edge("check_reply", END)
    g.add_edge("third_party_reply", END)
    g.add_edge("ask_rephrase", END)
    g.add_conditional_edges("propose_cancel", route_proposal, ["approve", END])
    g.add_edge("propose_record", "approve")
    g.add_conditional_edges("approve", route_approval, ["act", END])
    g.add_edge("act", END)
    return g.compile(checkpointer=checkpointer)


def mermaid() -> str:
    """O grafo em Mermaid, como está em docs/fluxo-do-agente.md.

    Sem estilos: o texto fica estável e o GitHub desenha sem depender de HTML
    nos rótulos. Um teste compara com o arquivo, e a doc não fica para trás.
    """
    return build_graph(InMemorySaver()).get_graph().draw_mermaid(with_styles=False)


class _RuntimeNode(Protocol):
    def __call__(self, state: CaseState, *, runtime: Runtime[Deps]) -> Awaitable[CaseState]: ...


def _with_deps(
    node: Callable[[CaseState, Deps], Awaitable[CaseState]],
) -> _RuntimeNode:
    """Entrega ao nó as dependências do runtime, para ele não depender do LangGraph."""

    # O LangGraph injeta o runtime pelo nome do parâmetro, só por keyword.
    async def run(state: CaseState, *, runtime: Runtime[Deps]) -> CaseState:
        return await node(state, runtime.context)

    return run


def _traced[N: Callable[..., Any]](name: str, node: N) -> N:
    """O nó dentro de um span, com a assinatura intacta.

    O LangGraph lê a assinatura para decidir o que injetar (o runtime), e o
    functools.wraps faz o inspect.signature enxergar a do nó original.
    """
    if inspect.iscoroutinefunction(node):

        @functools.wraps(node)
        async def run_async(*args: Any, **kwargs: Any) -> Any:
            with telemetry.node_span(name):
                return await node(*args, **kwargs)

        return cast(N, run_async)

    @functools.wraps(node)
    def run(*args: Any, **kwargs: Any) -> Any:
        with telemetry.node_span(name):
            return node(*args, **kwargs)

    return cast(N, run)


@asynccontextmanager
async def sqlite_checkpointer(path: Path) -> AsyncIterator[AsyncSqliteSaver]:
    """O checkpointer em arquivo, com o serializador que só aceita os tipos do estado.

    É o banco do agente, separado do banco do servidor MCP.
    """
    async with aiosqlite.connect(path) as conn:
        saver = AsyncSqliteSaver(conn, serde=checkpoint_serializer())
        await saver.setup()
        yield saver


def thread_config(case_id: CaseID) -> RunnableConfig:
    """O case_id é o thread_id: abrir o mesmo caso retoma o mesmo atendimento."""
    return {"configurable": {"thread_id": case_id}}


def round_input(case_id: CaseID, utterance: str | None = None, close: CloseRequest | None = None) -> CaseState:
    """A entrada de uma rodada, com os dois campos sempre presentes.

    Um campo omitido manteria o valor da rodada anterior no estado: um
    encerramento pedido antes voltaria a ser proposto numa fala qualquer.
    """
    return {"case_id": case_id, "utterance": utterance, "close": close}


if __name__ == "__main__":
    print(mermaid(), end="")
