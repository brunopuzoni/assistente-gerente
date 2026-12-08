"""Verificador de vazamento: a fala sugerida não pode dizer o que só o gerente sabe.

O dado restrito nunca chega ao agente, então o LLM não tem como copiá-lo. O
risco que sobra é outro: repetir um dado do gerente ou insinuar o motivo da
retenção, inventado ou deduzido. O verificador confere as duas coisas em
código, sem LLM, e erra para o lado do sigilo: um falso positivo troca a
fala pela fala segura, e um falso negativo daria ciência a quem não pode ter.

As citações da base de conhecimento passam pelo mesmo crivo (ADR 0009): citar
um trecho do gerente, ou um id inventado, reprova a fala como um vazamento.
"""

import re
import unicodedata
from collections.abc import Collection, Iterator, Sequence
from datetime import date, datetime

from pydantic import BaseModel

from assistant.contract import ForCustomer, ForManager

# Radicais que insinuam o motivo da retenção ou falam do terceiro. Casam no
# começo de uma palavra, sem acento e sem diferença de maiúsculas.
LEAK_TERMS: tuple[str, ...] = (
    "alerta",
    "suspeit",
    "fraud",
    "contestac",
    "denuncia",
    "investigac",
    "lavagem",
    "coaf",
    "comunicacao de operac",
    "conta de destino",
    "conta destino",
    "conta do recebedor",
    "conta do favorecido",
    "titular da conta que recebeu",
)

# Valores curtos demais casariam por acaso com palavras comuns da fala.
_MIN_VALUE_LENGTH = 4

_TERM_PATTERNS = tuple((term, re.compile(r"\b" + re.escape(term))) for term in LEAK_TERMS)

_PASSAGE_ID = r"gdn_[A-Za-z0-9]{1,32}"
# Um ou mais ids entre colchetes, com o espaço antes, para a fala não ficar
# com um espaço sobrando antes do ponto.
_CITATION = re.compile(rf"\s*\[\s*({_PASSAGE_ID}(?:\s*,\s*{_PASSAGE_ID})*)\s*\]")
_STRAY_ID = re.compile(rf"\b{_PASSAGE_ID}", re.IGNORECASE)


def find_leaks(
    text: str, manager_sections: Sequence[ForManager], customer_sections: Sequence[ForCustomer]
) -> tuple[str, ...]:
    """Os motivos para barrar a fala, ou uma tupla vazia se ela pode ir à cliente.

    Um valor do gerente que também é um fato da cliente não conta: a data em
    que o caso foi aberto pode ser a mesma do PIX, e a fala pode citar o PIX.
    """
    normalized = normalize(text)
    reasons = [f"termo: {term}" for term, pattern in _TERM_PATTERNS if pattern.search(normalized)]
    customer_values = {normalize(value) for section in customer_sections for _, value in _values(section)}
    for section in manager_sections:
        for field, value in _values(section):
            if normalize(value) not in customer_values and _contains_value(normalized, value):
                reasons.append(f"dado do gerente: {field}")
    return tuple(dict.fromkeys(reasons))


def normalize(text: str) -> str:
    """Minúsculas, sem acentos e com os espaços colapsados."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    without_marks = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(without_marks.split())


def _values(model: BaseModel) -> Iterator[tuple[str, str]]:
    """Os valores de uma seção como podem aparecer numa fala, com o nome do campo."""
    for field, value in model:
        yield from ((field, text) for text in _as_text(value))


def _as_text(value: object) -> Iterator[str]:
    match value:
        case str():
            yield value
        case datetime():
            yield f"{value:%d/%m/%Y}"
        case date():
            yield f"{value:%d/%m/%Y}"
            yield value.isoformat()
        case BaseModel():
            yield from (text for _, text in _values(value))
        case tuple() | list():
            for item in value:
                yield from _as_text(item)


def _contains_value(normalized_text: str, value: str) -> bool:
    needle = normalize(value)
    if len(needle) < _MIN_VALUE_LENGTH:
        return False
    return re.search(r"(?<!\w)" + re.escape(needle) + r"(?!\w)", normalized_text) is not None


def split_citations(text: str) -> tuple[str, tuple[str, ...]]:
    """A fala sem os marcadores de citação, e os ids citados, na ordem e sem repetição.

    Os marcadores saem do texto porque a fala é dita em voz alta.
    """
    cited = [i.strip() for match in _CITATION.finditer(text) for i in match.group(1).split(",")]
    return _CITATION.sub("", text).strip(), tuple(dict.fromkeys(cited))


def find_bad_citations(text: str, cited: Sequence[str], allowed: Collection[str]) -> tuple[str, ...]:
    """Os motivos para barrar a fala pelas citações.

    allowed são os ids dos trechos da cliente recuperados no atendimento. Um
    id que sobrou no texto, fora de um marcador, seria lido para a cliente.
    """
    reasons = [f"citação fora dos trechos da cliente: {passage}" for passage in cited if passage not in allowed]
    if _STRAY_ID.search(text):
        reasons.append("id de trecho no texto da fala")
    return tuple(reasons)
