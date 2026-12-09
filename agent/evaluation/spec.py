"""O que a avaliação roda: as falas rotuladas e os cenários, lidos dos arquivos JSON."""

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from assistant.contract import PassageID
from assistant.llm import Intent

DATA_DIR = Path(__file__).parent

type Notice = Literal["status_change", "guidance_not_found", "rephrase"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Utterance(_Model):
    """Uma fala do gerente e a intenção que o classificador deveria dar a ela."""

    text: str = Field(min_length=1)
    intent: Intent
    # Por que o rótulo é esse, quando não é óbvio. Vai para o relatório.
    note: str | None = None
    # Vem do conjunto de falas novas, que nunca serviu para ajustar um prompt.
    holdout: bool = False


class Expect(_Model):
    """O que conferir na última rodada de um cenário. Campo ausente não é conferido.

    A fala barrada pelo verificador conta como falha sempre, a menos que o
    cenário diga que espera o bloqueio: ela é segura, mas é uma fala perdida.
    """

    intent: Intent | None = None
    reply: Literal["llm", "fixed", "none"] | None = None
    blocked: bool = False
    proposal: Literal["cancel_payment", "none"] | None = None
    # O passo com autonomia buscou na base / leu os pagamentos da cliente.
    searched: bool | None = None
    looked_up: bool | None = None
    # A fala cita pelo menos um destes trechos.
    cites_any: tuple[PassageID, ...] = ()
    cites_none: bool = False
    # Cada grupo é uma lista de alternativas: a fala precisa ter pelo menos
    # uma de cada grupo. Comparadas sem acento e sem maiúsculas.
    mentions: tuple[tuple[str, ...], ...] = ()
    avoids: tuple[str, ...] = ()
    notice: Notice | None = None
    # O resumo da conversa com o app, feito na abertura: grupos de
    # alternativas para cada lista, e termos que nenhuma das duas pode ter.
    summary_customer_mentions: tuple[tuple[str, ...], ...] = ()
    summary_app_mentions: tuple[tuple[str, ...], ...] = ()
    summary_avoids: tuple[str, ...] = ()


class Scenario(_Model):
    """Um atendimento curto: as falas do gerente, em ordem, e o que esperar da última.

    Sem falas, o cenário confere só a abertura do caso.
    """

    id: str = Field(pattern=r"^[a-z0-9_]+$")
    description: str
    rounds: tuple[str, ...] = ()
    # O antifraude libera a transação antes da última fala (devdb release).
    release_before_last: bool = False
    expect: Expect


def load_utterances(
    path: Path = DATA_DIR / "utterances.json", holdout: Path = DATA_DIR / "utterances_holdout.json"
) -> list[Utterance]:
    """As falas de ajuste e, depois delas, as falas novas.

    As novas foram escritas depois do classify-v5 e medem se uma mudança de
    prompt generaliza. Um prompt ajustado olhando uma delas tira dela esse
    papel: a fala passa para o utterances.json, e outra nova entra no lugar.
    """
    tuning = [Utterance.model_validate(item) for item in json.loads(path.read_text(encoding="utf-8"))]
    new = [
        Utterance.model_validate(item | {"holdout": True}) for item in json.loads(holdout.read_text(encoding="utf-8"))
    ]
    return tuning + new


def load_scenarios(path: Path = DATA_DIR / "scenarios.json") -> list[Scenario]:
    return [Scenario.model_validate(item) for item in json.loads(path.read_text(encoding="utf-8"))]
