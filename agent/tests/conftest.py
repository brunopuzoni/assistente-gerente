from collections.abc import AsyncIterator

import pytest
from mcp import Client

from assistant.bank import BankClient
from assistant.nodes import Deps
from tests.fake_server import FakeData, build_server
from tests.fakes import FakeClassifier, FakeLanguageModel


# O plugin do anyio, e não o pytest-asyncio, porque o SDK de MCP usa cancel
# scopes do anyio: o fixture precisa abrir e fechar o cliente na mesma task.
@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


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
def deps(bank: BankClient, classifier: FakeClassifier, model: FakeLanguageModel) -> Deps:
    return Deps(bank=bank, classifier=classifier, model=model)
