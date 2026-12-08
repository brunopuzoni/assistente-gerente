import re
from pathlib import Path

from assistant.graph import mermaid

DOC = Path(__file__).resolve().parents[2] / "docs" / "fluxo-do-agente.md"


def test_the_documented_graph_is_the_one_that_runs() -> None:
    blocks = re.findall(r"```mermaid\n(.*?)```", DOC.read_text(encoding="utf-8"), flags=re.DOTALL)

    assert len(blocks) == 1
    assert blocks[0].strip() == mermaid().strip(), (
        "o diagrama em docs/fluxo-do-agente.md está desatualizado: "
        "rode `uv run python -m assistant.graph` e troque o bloco mermaid"
    )
