"""Gera o docs/avaliacao.md a partir de todos os resultados gravados.

O relatório é regenerado inteiro a cada execução: a tabela do topo compara
todas as execuções, e o detalhe mostra a última de cada combinação de modelos.
"""

import math
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from assistant.llm import INTENTS
from evaluation.results import EvalRun, LLMCall, UtteranceResult, load_runs

REPORT_PATH = Path(__file__).resolve().parents[2] / "docs" / "avaliacao.md"

HEADER = "\n".join(
    [
        "# Avaliação do agente",
        "",
        "> Gerado por `make agent-eval` a partir de `agent/evaluation/results/`. "
        "Não edite à mão: rode a avaliação de novo.",
        "",
        "A avaliação chama o servidor MCP e o Claude de verdade, sob demanda e fora da CI "
        "([ADR 0011](adr/0011-avaliacao-do-agente.md)). Tem duas camadas:",
        "",
        "- **Falas rotuladas**: só o classificador, que recebe a fala do gerente e o PIX do atendimento. Mede o "
        "acerto por intenção. As falas de ajuste (`agent/evaluation/utterances.json`) guiaram o prompt; as falas "
        "novas (`utterances_holdout.json`) foram escritas depois e medem se o ajuste generaliza.",
        "- **Cenários** (`agent/evaluation/scenarios.json`): o grafo inteiro, com banco novo a cada cenário. "
        "Cada cenário confere, em código, a intenção, a fala (do LLM, fixa ou nenhuma), as tools usadas, as "
        "citações e os termos que a fala deve ou não ter. Três invariantes valem para todos: nada muda no banco "
        "sem aprovação, a fala final não tem dado do gerente e toda citação é de um trecho da cliente recuperado "
        "na rodada. Uma fala barrada pelo verificador conta como falha: é segura, mas é uma fala perdida.",
        "",
        "Cada item roda várias vezes, porque o modelo não é determinístico: `2/3` quer dizer que passou em "
        "duas de três.",
        "",
    ]
)


def write_report(runs: Sequence[EvalRun] | None = None, path: Path = REPORT_PATH) -> Path:
    path.write_text(render(load_runs() if runs is None else runs), encoding="utf-8")
    return path


def render(runs: Sequence[EvalRun]) -> str:
    lines = [HEADER]
    if not runs:
        return "\n".join([*lines, "Nenhuma execução ainda.", ""])
    lines += [
        "## Execuções",
        "",
        "| Data (UTC) | Modelos | Prompts | Falas de ajuste | Falas novas | Cenários | Rodada (média / p95) | Custo |",
        "|---|---|---|---|---|---|---|---|",
    ]
    lines += [_summary_row(run) for run in runs]
    latest = {run.label: run for run in runs}
    for run in latest.values():
        lines += ["", *_details(run)]
    return "\n".join(lines) + "\n"


def _summary_row(run: EvalRun) -> str:
    prompts = ", ".join(run.prompts.values())
    tuning = [u for u in run.utterances if not u.holdout]
    new = [u for u in run.utterances if u.holdout]
    scen_hits = sum(s.passes for s in run.scenarios)
    scen_total = sum(len(s.runs) for s in run.scenarios)
    rounds = [ms for s in run.scenarios for r in s.runs for ms in r.round_ms]
    return (
        f"| {run.started_at:%Y-%m-%d %H:%M} | {run.label} | {prompts} | {_utter_ratio(tuning)} | {_utter_ratio(new)} "
        f"| {_ratio(scen_hits, scen_total)} | {_seconds(rounds)} | {_cost(run.llm_calls)} |"
    )


def _details(run: EvalRun) -> list[str]:
    lines = [f"## {run.label}, {run.started_at:%Y-%m-%d %H:%M} UTC"]
    if run.utterances:
        lines += ["", "### Classificação", "", "| Intenção | Falas de ajuste | Falas novas |", "|---|---|---|"]
        for intent in INTENTS:
            items = [u for u in run.utterances if u.expected == intent]
            if items:
                tuning = _utter_ratio([u for u in items if not u.holdout])
                new = _utter_ratio([u for u in items if u.holdout])
                lines.append(f"| `{intent}` | {tuning} | {new} |")
        wrong = [u for u in run.utterances if u.hits < len(u.runs)]
        if wrong:
            lines += ["", "Falas com erro:", ""]
            for u in wrong:
                got = Counter(r.got for r in u.runs if r.got != u.expected)
                given = ", ".join(f"`{intent}` {n}x" for intent, n in got.most_common())
                note = f" ({u.note})" if u.note else ""
                tag = " *(nova)*" if u.holdout else ""
                lines.append(f'- "{u.text}"{tag}: esperada `{u.expected}`, veio {given}{note}')
    if run.scenarios:
        lines += ["", "### Cenários", "", "| Cenário | Passou | O que confere |", "|---|---|---|"]
        lines += [f"| `{s.id}` | {s.passes}/{len(s.runs)} | {s.description} |" for s in run.scenarios]
        failed = [s for s in run.scenarios if s.passes < len(s.runs)]
        if failed:
            lines += ["", "Falhas:", ""]
            for s in failed:
                reasons = Counter(reason for r in s.runs for reason in r.failures)
                for reason, n in reasons.most_common():
                    lines.append(f"- `{s.id}`: {reason} ({n}x)")
    lines += ["", *_stages(run.llm_calls)]
    return lines


def _stages(calls: Sequence[LLMCall]) -> list[str]:
    lines = [
        "### Chamadas ao modelo por etapa",
        "",
        "| Etapa | Chamadas | Latência (média / p95) | Tokens (entrada / saída, média) | Custo |",
        "|---|---|---|---|---|",
    ]
    for stage in sorted({c.stage for c in calls}):
        items = [c for c in calls if c.stage == stage]
        tokens_in = _mean([c.input_tokens for c in items if c.input_tokens is not None])
        tokens_out = _mean([c.output_tokens for c in items if c.output_tokens is not None])
        lines.append(
            f"| `{stage}` | {len(items)} | {_seconds([c.duration_ms for c in items])} "
            f"| {tokens_in:.0f} / {tokens_out:.0f} | {_cost(items)} |"
        )
    return lines


def _utter_ratio(items: Sequence[UtteranceResult]) -> str:
    return _ratio(sum(u.hits for u in items), sum(len(u.runs) for u in items))


def _ratio(hits: int, total: int) -> str:
    return f"{hits}/{total} ({hits / total:.0%})" if total else "—"


def _seconds(ms: Sequence[int]) -> str:
    if not ms:
        return "—"
    ordered = sorted(ms)
    p95 = ordered[math.ceil(0.95 * len(ordered)) - 1]
    return f"{_mean(ordered) / 1000:.1f} s / {p95 / 1000:.1f} s"


def _mean(values: Sequence[int]) -> float:
    return sum(values) / len(values) if values else 0.0


def _cost(calls: Sequence[LLMCall]) -> str:
    costs = [c.cost_usd() for c in calls]
    if not costs or any(c is None for c in costs):
        return "—"
    return f"US$ {sum(c for c in costs if c is not None):.4f}"
