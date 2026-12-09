"""O servidor MCP descartável da avaliação, com um banco novo por cenário.

O scripts/eval.sh compila os binários e gera as chaves; aqui eles são só
executados. Cada cenário recebe um banco recém-semeado: um cenário que libera
a transação não pode contaminar o seguinte, e o devdb reset apaga o arquivo,
então o servidor precisa estar parado durante ele.

O token sai novo a cada subida do servidor: ele vale 30 minutos, e uma
execução com um modelo mais lento pode passar disso.
"""

import os
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Self

import httpx2
from pydantic import SecretStr

READY_TIMEOUT_S = 10.0


class EvalSetupError(Exception):
    """O ambiente da avaliação não está pronto: falta variável, binário ou o servidor não subiu."""


@dataclass(frozen=True)
class EvalServer:
    mcp_bin: Path
    devdb_bin: Path
    devtoken_bin: Path
    work: Path
    addr: str

    @classmethod
    def from_env(cls) -> Self:
        try:
            return cls(
                mcp_bin=Path(os.environ["EVAL_MCP_BIN"]),
                devdb_bin=Path(os.environ["EVAL_DEVDB_BIN"]),
                devtoken_bin=Path(os.environ["EVAL_DEVTOKEN_BIN"]),
                work=Path(os.environ["EVAL_WORK"]),
                addr=os.environ["EVAL_ADDR"],
            )
        except KeyError as err:
            raise EvalSetupError(f"falta {err.args[0]}: rode a avaliação com make agent-eval") from None

    @property
    def url(self) -> str:
        return f"http://{self.addr}/mcp"

    @property
    def db(self) -> Path:
        return self.work / "eval.db"

    def token(self) -> SecretStr:
        """Um token novo do gerente do caso da demo."""
        out = subprocess.run(
            [self.devtoken_bin, "token", "-key", str(self.work / "jwt.key"), "-sub", "G001"],
            check=True,
            capture_output=True,
            text=True,
        )
        return SecretStr(out.stdout.strip())

    def release(self) -> None:
        """O antifraude libera a transação do caso, com o servidor no ar, como o make db-release."""
        self._devdb("release")

    @contextmanager
    def running(self) -> Iterator[None]:
        """Recria o banco, sobe o servidor e o derruba no fim."""
        self._devdb("reset")
        # Sem as variáveis do OpenTelemetry: a avaliação não manda telemetria,
        # e um coletor ausente atrasaria cada parada do servidor.
        env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
        env |= {"MCP_ADDR": self.addr, "MCP_DB": str(self.db), "MCP_JWT_PUBLIC_KEY": str(self.work / "jwt.pub")}
        with (self.work / "server.log").open("ab") as log:
            proc = subprocess.Popen([self.mcp_bin], env=env, stdout=log, stderr=log)
            try:
                self._wait_ready(proc)
                yield
            finally:
                proc.terminate()
                proc.wait(timeout=10)

    def _devdb(self, command: str) -> None:
        subprocess.run([self.devdb_bin, command, "-db", str(self.db)], check=True, capture_output=True)

    def _wait_ready(self, proc: subprocess.Popen[bytes]) -> None:
        deadline = time.monotonic() + READY_TIMEOUT_S
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise EvalSetupError(f"o servidor MCP saiu ao subir; veja {self.work / 'server.log'}")
            try:
                if httpx2.get(f"http://{self.addr}/healthz", timeout=1.0).is_success:
                    return
            except httpx2.TransportError:
                pass
            time.sleep(0.1)
        raise EvalSetupError(f"o servidor MCP não subiu em {self.addr}")
