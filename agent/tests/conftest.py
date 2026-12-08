from collections.abc import AsyncIterator

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from mcp import Client

from assistant.bank import BankClient
from assistant.graph import CaseGraph, build_graph
from assistant.nodes import Deps
from assistant.state import checkpoint_serializer
from assistant.telemetry import ENDPOINT_VARS
from tests.fake_server import FakeData, build_server
from tests.fakes import FakeClassifier, FakeLanguageModel


# O plugin do anyio, e não o pytest-asyncio, porque o SDK de MCP usa cancel
# scopes do anyio: o fixture precisa abrir e fechar o cliente na mesma task.
@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _no_outside_services(monkeypatch: pytest.MonkeyPatch) -> None:
    """O make exporta o .env para os testes: nenhum deles pode chamar o
    modelo de verdade nem mandar telemetria para um coletor."""
    for name in ("ANTHROPIC_API_KEY", *ENDPOINT_VARS):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def data() -> FakeData:
    return FakeData()


@pytest.fixture
async def bank(data: FakeData) -> AsyncIterator[BankClient]:
    async with Client(build_server(data), cache=None) as client:
        yield BankClient(client)


@pytest.fixture
def classifier() -> FakeClassifier:
    return FakeClassifier(
        intents={
            "Quando o dinheiro cai?": "deadline_question",
            "Por que retiveram?": "third_party_question",
            "Ela quer cancelar": "cancel_request",
        }
    )


@pytest.fixture
def model() -> FakeLanguageModel:
    return FakeLanguageModel()


@pytest.fixture
def graph() -> CaseGraph:
    return build_graph(InMemorySaver(serde=checkpoint_serializer()))


@pytest.fixture
def deps(bank: BankClient, classifier: FakeClassifier, model: FakeLanguageModel) -> Deps:
    return Deps(bank=bank, classifier=classifier, model=model)
