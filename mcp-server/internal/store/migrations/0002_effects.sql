-- Tools com efeito: fechamento do caso, idempotência e auditoria.

-- A chave primária deixa um único fechamento por caso.
CREATE TABLE case_records (
    case_id     TEXT PRIMARY KEY REFERENCES cases (id),
    manager_id  TEXT NOT NULL REFERENCES managers (id),
    outcome     TEXT NOT NULL CHECK (outcome IN ('payment_kept', 'payment_cancelled', 'no_decision')),
    notes       TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);

-- Uma linha por chave usada, gravada na mesma transação do efeito. A resposta
-- fica guardada para que a repetição devolva o primeiro resultado sem aplicar
-- o efeito de novo. request_hash é o SHA-256 da tool e da entrada: basta para
-- recusar a mesma chave com outra entrada, sem uma segunda cópia das notas do
-- gerente. A entrada aceita fica nas tabelas do efeito, e os ids, na
-- auditoria. A entrada de uma recusa não é guardada, só o resultado.
CREATE TABLE idempotency_keys (
    idempotency_key TEXT PRIMARY KEY,
    manager_id      TEXT NOT NULL REFERENCES managers (id),
    tool            TEXT NOT NULL,
    request_hash    TEXT NOT NULL,
    response        TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

-- Uma linha por chamada com resultado de negócio, inclusive recusas e
-- repetições. Sem chaves estrangeiras: o histórico não depende de as linhas
-- de origem continuarem existindo.
CREATE TABLE audit_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at      TEXT NOT NULL,
    manager_id      TEXT NOT NULL,
    tool            TEXT NOT NULL,
    case_id         TEXT NOT NULL,
    payment_id      TEXT,
    idempotency_key TEXT NOT NULL,
    outcome         TEXT NOT NULL,
    replayed        INTEGER NOT NULL CHECK (replayed IN (0, 1))
);

-- O próprio banco recusa alterar ou apagar a auditoria, em vez de depender de
-- nenhuma query fazer isso. Em produção, o equivalente é o usuário do serviço
-- só ter permissão de INSERT.
CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log é append-only');
END;

CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log é append-only');
END;
