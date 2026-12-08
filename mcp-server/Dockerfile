# syntax=docker/dockerfile:1

FROM golang:1.27.3-trixie AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN --mount=type=cache,target=/go/pkg/mod go mod download
COPY . .
ARG VERSION=dev
# Sem CGO: o driver do SQLite é Go puro, e o binário estático roda numa
# imagem sem libc. Os diretórios vazios viram /data e /keys já com o dono
# certo, porque um volume novo herda o dono do diretório da imagem.
RUN --mount=type=cache,target=/go/pkg/mod \
    --mount=type=cache,target=/root/.cache/go-build \
    CGO_ENABLED=0 go build -trimpath -ldflags "-s -w -X main.version=${VERSION}" -o /out/bin/mcp-server ./cmd/mcp-server && \
    CGO_ENABLED=0 go build -trimpath -ldflags "-s -w" -o /out/bin/devtoken ./cmd/devtoken && \
    CGO_ENABLED=0 go build -trimpath -ldflags "-s -w" -o /out/bin/devdb ./cmd/devdb && \
    mkdir -p /out/data /out/keys

# Emissor de chaves e tokens e preparo do banco, só para desenvolvimento.
# Numa imagem separada, para a do servidor não carregar o emissor de tokens.
# A variante debug traz o shell do busybox, que o preparo do Compose usa.
FROM gcr.io/distroless/static-debian13:debug-nonroot AS devtools
COPY --from=build /out/bin/devtoken /out/bin/devdb /usr/local/bin/
COPY --from=build --chown=65532:65532 /out/data /data
COPY --from=build --chown=65532:65532 /out/keys /keys
ENV MCP_DB=/data/assistente.db
ENTRYPOINT []
CMD ["devtoken"]

FROM gcr.io/distroless/static-debian13:nonroot AS server
COPY --from=build /out/bin/mcp-server /usr/local/bin/mcp-server
COPY --from=build --chown=65532:65532 /out/data /data
COPY --from=build --chown=65532:65532 /out/keys /keys
ENV MCP_ADDR=:8080 \
    MCP_DB=/data/assistente.db \
    MCP_JWT_PUBLIC_KEY=/keys/jwt.pub
EXPOSE 8080
ENTRYPOINT ["/usr/local/bin/mcp-server"]
