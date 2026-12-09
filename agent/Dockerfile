# syntax=docker/dockerfile:1

FROM ghcr.io/astral-sh/uv:0.13.13 AS uv

FROM python:3.15-slim-trixie AS build
COPY --from=uv /uv /usr/local/bin/uv
# O Python é o da imagem: o uv não baixa outro, e o ambiente virtual vai para
# a imagem final, que tem o mesmo Python no mesmo caminho.
ENV UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
WORKDIR /src
# As dependências numa camada própria: mudar o código não as reinstala.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    uv sync --locked --no-default-groups --no-install-project
COPY . .
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-default-groups --no-editable

FROM python:3.15-slim-trixie
RUN useradd --system --uid 10001 --create-home agente && \
    install -d -o agente -g agente /state
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    AGENT_STATE_DB=/state/atendimentos.sqlite
USER agente
WORKDIR /home/agente
ENTRYPOINT ["assistente"]
