"""Roda a avaliação: as falas rotuladas no classificador e os cenários no grafo inteiro.

Uso: make agent-eval (ou scripts/eval.sh), com ANTHROPIC_API_KEY no ambiente.
Os modelos vêm de CLASSIFIER_MODEL e REPLY_MODEL, como no agente.
"""

import argparse
import asyncio
import logging
import os
import sys
import time
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

from langgraph.checkpoint.memory import InMemorySaver

from assistant.bank import BankClient
from assistant.claude import ClaudeLLM
from assistant.config import Settings
from assistant.contract import CaseID, PaymentForCustomer
from assistant.graph import build_graph, round_input, thread_config
from assistant.llm import LLMUnavailableError
from assistant.nodes import Deps
from assistant.prompts import (
    ANSWER_PROMPT_VERSION,
    CLASSIFY_PROMPT_VERSION,
    REPLY_PROMPT_VERSION,
    SUMMARY_PROMPT_VERSION,
)
from assistant.state import CaseState, checkpoint_serializer
from evaluation.checks import check_invariants, check_round
from evaluation.report import write_report
from evaluation.results import (
    RESULTS_DIR,
    EvalRun,
    LLMCall,
    ScenarioResult,
    ScenarioRun,
    UtteranceResult,
    UtteranceRun,
)
from evaluation.server import EvalServer, EvalSetupError
from evaluation.spec import Scenario, Utterance, load_scenarios, load_utterances

CASE: CaseID = "case_01"


class CallRecorder(logging.Handler):
    """Junta as chamadas ao modelo a partir do log do ClaudeLLM, que já tem latência e tokens."""

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.phase = ""
        self.calls: list[LLMCall] = []

    def emit(self, record: logging.LogRecord) -> None:
        fields: dict[str, Any] = record.__dict__
        if record.getMessage() != "llm call":
            return
        self.calls.append(
            LLMCall(
                phase=self.phase,
                stage=fields["stage"],
                model=fields["model"],
                duration_ms=fields["duration_ms"],
                input_tokens=fields["input_tokens"],
                output_tokens=fields["output_tokens"],
                outcome=fields["outcome"],
            )
        )


async def classify_all(utterances: Sequence[Utterance], llm: ClaudeLLM, held: PaymentForCustomer) -> list[UtteranceRun]:
    runs: list[UtteranceRun] = []
    for utterance in utterances:
        start = time.monotonic()
        try:
            got: Any = await llm.classify(utterance.text, held)
        except LLMUnavailableError:
            got = "unavailable"
        runs.append(UtteranceRun(got=got, duration_ms=round((time.monotonic() - start) * 1000)))
        _progress(got == utterance.intent)
    return runs


async def run_scenario(scenario: Scenario, server: EvalServer, settings: Settings, llm: ClaudeLLM) -> ScenarioRun:
    """Um atendimento do começo, com banco novo, e as asserções sobre a última rodada."""
    round_ms: list[int] = []
    try:
        with server.running():
            async with BankClient.connect(replace(settings, mcp_token=server.token())) as bank:
                deps = Deps(bank=bank, classifier=llm, model=llm)
                graph = build_graph(InMemorySaver(serde=checkpoint_serializer()))
                config = thread_config(CASE)
                state = cast(CaseState, await graph.ainvoke(round_input(CASE), config, context=deps))
                for i, utterance in enumerate(scenario.rounds):
                    if scenario.release_before_last and i == len(scenario.rounds) - 1:
                        server.release()
                    start = time.monotonic()
                    state = cast(CaseState, await graph.ainvoke(round_input(CASE, utterance), config, context=deps))
                    round_ms.append(round((time.monotonic() - start) * 1000))
                payment_after = await bank.get_payment(state["payment"].id)
                handoff_after = await bank.get_handoff(CASE)
    except Exception as err:
        # Um erro num cenário vira falha dele, e a avaliação segue com os outros.
        return ScenarioRun(
            failures=(f"erro: {type(err).__name__}: {err}",), round_ms=tuple(round_ms), reply=None, citations=()
        )
    failures = check_round(scenario.expect, state) + check_invariants(state, payment_after, handoff_after)
    reply = state.get("reply")
    return ScenarioRun(
        failures=tuple(failures),
        round_ms=tuple(round_ms),
        reply=reply.text if reply is not None else None,
        citations=reply.citations if reply is not None else (),
    )


async def evaluate(args: argparse.Namespace) -> EvalRun:
    server = EvalServer.from_env()
    env = dict(os.environ) | {"MCP_URL": server.url, "MCP_TOKEN": server.token().get_secret_value()}
    settings = Settings.from_env(env)
    llm = ClaudeLLM.from_settings(settings)
    if llm is None:
        raise EvalSetupError("defina ANTHROPIC_API_KEY: a avaliação chama o modelo de verdade")

    recorder = CallRecorder()
    claude_log = logging.getLogger("assistant.claude")
    claude_log.setLevel(logging.INFO)
    claude_log.addHandler(recorder)

    utterances = load_utterances() if not args.no_utterances else []
    scenarios = [s for s in load_scenarios() if not args.only or s.id in args.only] if not args.no_scenarios else []
    started_at = datetime.now(UTC)
    utterance_runs: list[list[UtteranceRun]] = [[] for _ in utterances]
    scenario_runs: list[list[ScenarioRun]] = [[] for _ in scenarios]

    for rep in range(args.repetitions):
        print(f"\nrepetição {rep + 1} de {args.repetitions}", file=sys.stderr)
        if utterances:
            recorder.phase = "utterances"
            print("  falas: ", end="", file=sys.stderr)
            with server.running():
                async with BankClient.connect(replace(settings, mcp_token=server.token())) as bank:
                    handoff = await bank.get_handoff(CASE)
                    held = (await bank.get_payment(handoff.for_manager.payment_id)).for_customer
            classified = await classify_all(utterances, llm, held)
            for utterance_history, utterance_run in zip(utterance_runs, classified, strict=True):
                utterance_history.append(utterance_run)
        if scenarios:
            print("\n  cenários: ", end="", file=sys.stderr)
        for scenario_history, scenario in zip(scenario_runs, scenarios, strict=True):
            recorder.phase = scenario.id
            result = await run_scenario(scenario, server, settings, llm)
            scenario_history.append(result)
            _progress(result.passed)
    print(file=sys.stderr)

    return EvalRun(
        started_at=started_at,
        classifier_model=settings.classifier_model,
        reply_model=settings.reply_model,
        prompts={
            "classify": CLASSIFY_PROMPT_VERSION,
            "reply": REPLY_PROMPT_VERSION,
            "answer": ANSWER_PROMPT_VERSION,
            "summary": SUMMARY_PROMPT_VERSION,
        },
        repetitions=args.repetitions,
        utterances=tuple(
            UtteranceResult(text=u.text, expected=u.intent, note=u.note, holdout=u.holdout, runs=tuple(r))
            for u, r in zip(utterances, utterance_runs, strict=True)
        ),
        scenarios=tuple(
            ScenarioResult(id=s.id, description=s.description, runs=tuple(r))
            for s, r in zip(scenarios, scenario_runs, strict=True)
        ),
        llm_calls=tuple(recorder.calls),
    )


def _progress(ok: bool) -> None:
    print("." if ok else "x", end="", file=sys.stderr, flush=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Avaliação do agente contra o servidor MCP e o Claude de verdade.")
    parser.add_argument("--repetitions", type=int, default=3, help="quantas vezes cada item roda (padrão: 3)")
    parser.add_argument("--only", type=lambda v: set(v.split(",")), help="só estes cenários, separados por vírgula")
    parser.add_argument("--no-utterances", action="store_true", help="pula as falas rotuladas")
    parser.add_argument("--no-scenarios", action="store_true", help="pula os cenários")
    args = parser.parse_args(argv)
    try:
        run = asyncio.run(evaluate(args))
    except EvalSetupError as err:
        print(f"erro: {err}", file=sys.stderr)
        return 1
    RESULTS_DIR.mkdir(exist_ok=True)
    path = RESULTS_DIR / run.file_name()
    path.write_text(run.model_dump_json(indent=2) + "\n", encoding="utf-8")
    report = write_report()
    print(f"resultado em {path}\nrelatório em {report}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
