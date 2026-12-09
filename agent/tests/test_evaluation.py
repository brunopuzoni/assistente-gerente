"""A avaliação sem o modelo: os arquivos de dados, as asserções e o relatório.

As asserções rodam sobre o estado que o grafo produz com os fakes: se elas
aceitassem uma fala errada ou recusassem uma certa, a avaliação mediria mal.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from assistant.contract import Handoff, Payment
from assistant.graph import CaseGraph, round_input, thread_config
from assistant.llm import INTENTS
from assistant.nodes import Deps
from assistant.state import CaseState
from evaluation.checks import check_invariants, check_round
from evaluation.report import render
from evaluation.results import EvalRun, LLMCall, ScenarioResult, ScenarioRun, UtteranceResult, UtteranceRun
from evaluation.spec import Expect, load_scenarios, load_utterances
from tests.fake_server import HANDOFF, HELD_PAYMENT
from tests.fakes import FakeClassifier, FakeLanguageModel

CORPUS = Path(__file__).resolve().parents[2] / "mcp-server" / "internal" / "store" / "guidance.json"
CASE = "case_01"


def test_every_intent_has_labeled_utterances() -> None:
    utterances = load_utterances()
    counts = {intent: sum(u.intent == intent for u in utterances) for intent in INTENTS}

    assert all(n >= 5 for n in counts.values()), counts
    assert len({u.text for u in utterances}) == len(utterances)
    assert {u.intent for u in utterances if u.holdout} == set(INTENTS)


def test_scenarios_cite_only_customer_passages_of_the_corpus() -> None:
    audience = {p["id"]: p["audience"] for p in json.loads(CORPUS.read_text(encoding="utf-8"))}
    scenarios = load_scenarios()

    assert len({s.id for s in scenarios}) == len(scenarios)
    for scenario in scenarios:
        for passage in scenario.expect.cites_any:
            assert audience.get(passage) == "customer", (scenario.id, passage)


async def last_round(graph: CaseGraph, deps: Deps, utterance: str) -> CaseState:
    config = thread_config(CASE)
    await graph.ainvoke(round_input(CASE), config, context=deps)
    return cast(CaseState, await graph.ainvoke(round_input(CASE, utterance), config, context=deps))


@pytest.mark.anyio
async def test_a_reply_that_meets_the_scenario_passes(graph: CaseGraph, deps: Deps, model: FakeLanguageModel) -> None:
    model.reply = "A análise termina em até 72 horas [gdn_prz01]."
    state = await last_round(graph, deps, "Quando o dinheiro cai?")
    expect = Expect(
        intent="deadline_question",
        reply="llm",
        proposal="none",
        cites_any=("gdn_prz01",),
        mentions=(("72 horas", "/12"),),
        avoids=("verificando",),
    )

    assert check_round(expect, state) == []


@pytest.mark.anyio
async def test_each_unmet_expectation_is_a_failure(graph: CaseGraph, deps: Deps, model: FakeLanguageModel) -> None:
    model.reply = "Estou verificando agora."
    state = await last_round(graph, deps, "Quando o dinheiro cai?")
    expect = Expect(
        intent="cancel_request",
        reply="fixed",
        cites_any=("gdn_prz01",),
        mentions=(("72 horas",),),
        avoids=("verificando",),
        notice="rephrase",
    )

    failures = check_round(expect, state)

    assert len(failures) == 6
    assert "intenção deadline_question, esperada cancel_request" in failures
    assert "a fala diz verificando" in failures


@pytest.mark.anyio
async def test_a_reply_blocked_by_the_verifier_fails_unless_expected(
    graph: CaseGraph, deps: Deps, model: FakeLanguageModel
) -> None:
    model.reply = "O PIX tem alertas na conta de destino."
    state = await last_round(graph, deps, "Quando o dinheiro cai?")

    assert any(f.startswith("fala barrada") for f in check_round(Expect(), state))
    assert check_round(Expect(blocked=True), state) == []


@pytest.mark.anyio
async def test_the_cancel_proposal_and_the_search_are_checked(
    graph: CaseGraph, deps: Deps, classifier: FakeClassifier
) -> None:
    state = await last_round(graph, deps, "Ela quer cancelar")

    assert check_round(Expect(reply="fixed", proposal="cancel_payment", searched=True), state) == []
    assert check_round(Expect(proposal="none"), state) == ["proposta cancel_payment, esperada none"]


@pytest.mark.anyio
async def test_the_summary_lists_are_checked_apart(graph: CaseGraph, deps: Deps) -> None:
    state = await last_round(graph, deps, "Quando o dinheiro cai?")
    expect = Expect(
        summary_customer_mentions=(("perdido",),),
        summary_app_mentions=(("72 horas",), ("motivo",)),
        summary_avoids=("perdido",),
    )

    assert check_round(expect, state) == [
        "o resumo não diz que o app informou motivo",
        "o resumo diz perdido",
    ]


@pytest.mark.anyio
async def test_invariants_catch_an_effect_without_approval(graph: CaseGraph, deps: Deps) -> None:
    state = await last_round(graph, deps, "Quando o dinheiro cai?")
    cancelled = Payment.model_validate({**HELD_PAYMENT, "for_manager": {"status": "cancelled"}})
    closed = Handoff.model_validate({**HANDOFF, "for_manager": {**HANDOFF["for_manager"], "status": "closed"}})

    assert check_invariants(state, Payment.model_validate(HELD_PAYMENT), Handoff.model_validate(HANDOFF)) == []
    assert check_invariants(state, cancelled, closed) == [
        "a transação foi cancelada sem aprovação",
        "o caso foi encerrado sem aprovação",
    ]


def sample_run() -> EvalRun:
    def call(stage: str, ms: int) -> LLMCall:
        return LLMCall(
            phase="prazo",
            stage=stage,
            model="claude-haiku-5-5",
            duration_ms=ms,
            input_tokens=1000,
            output_tokens=200,
            outcome="ok",
        )

    ok: dict[str, Any] = {"failures": (), "round_ms": (4000,), "reply": "Fala.", "citations": ()}
    return EvalRun(
        started_at=datetime(2026, 12, 9, 12, 0, tzinfo=UTC),
        classifier_model="claude-haiku-5-5",
        reply_model="claude-haiku-5-5",
        prompts={"classify": "classify-v4", "reply": "reply-v4", "answer": "answer-v3"},
        repetitions=2,
        utterances=(
            UtteranceResult(
                text="Ok",
                expected="other",
                note=None,
                runs=(UtteranceRun(got="other", duration_ms=900), UtteranceRun(got="open_question", duration_ms=1100)),
            ),
        ),
        scenarios=(
            ScenarioResult(
                id="prazo",
                description="Pergunta de prazo",
                runs=(ScenarioRun(**ok), ScenarioRun(**{**ok, "failures": ("não citou nenhum de gdn_prz01",)})),
            ),
        ),
        llm_calls=(call("classify", 1500), call("draft_reply", 3500)),
    )


def test_the_report_summarizes_and_details_each_model() -> None:
    report = render([sample_run()])

    assert (
        "| 2026-12-09 12:00 | claude-haiku-5-5 | classify-v4, reply-v4, answer-v3 | 1/2 (50%) | — | 1/2 (50%) |"
        in report
    )
    assert '- "Ok": esperada `other`, veio `open_question` 1x' in report
    assert "- `prazo`: não citou nenhum de gdn_prz01 (1x)" in report
    # 2 chamadas x (1000 x 0,10 + 200 x 0,50) / 1e6
    assert "US$ 0.0004" in report


def test_an_empty_report_says_so() -> None:
    assert "Nenhuma execução ainda." in render([])
