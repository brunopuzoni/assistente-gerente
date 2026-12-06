from collections.abc import AsyncIterator

import pytest
from mcp import Client

from assistant.bank import BankClient
from tests.fake_server import FakeData, build_server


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
