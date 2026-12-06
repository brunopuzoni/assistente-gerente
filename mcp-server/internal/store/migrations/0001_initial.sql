-- Sistemas simulados do atendimento. Datas em TEXT, RFC 3339 em UTC e sem
-- fração de segundo, para que a ordem do texto seja a ordem do tempo.

CREATE TABLE managers (
    id                   TEXT PRIMARY KEY,
    name                 TEXT NOT NULL,
    approval_limit_cents INTEGER NOT NULL CHECK (approval_limit_cents >= 0)
);

-- A carteira do gerente é o conjunto de clientes com o manager_id dele.
CREATE TABLE customers (
    id             TEXT PRIMARY KEY,
    manager_id     TEXT NOT NULL REFERENCES managers (id),
    name           TEXT NOT NULL,
    account_status TEXT NOT NULL CHECK (account_status IN ('active', 'blocked')),
    segment        TEXT NOT NULL,
    customer_since TEXT NOT NULL
);

CREATE INDEX customers_manager_id ON customers (manager_id);

CREATE TABLE payments (
    id              TEXT PRIMARY KEY,
    customer_id     TEXT NOT NULL REFERENCES customers (id),
    amount_cents    INTEGER NOT NULL CHECK (amount_cents > 0),
    recipient_name  TEXT NOT NULL,
    paid_at         TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('held', 'released', 'cancelled', 'returned')),
    review_deadline TEXT
);

CREATE INDEX payments_customer_id_paid_at ON payments (customer_id, paid_at);

-- Dado restrito: nenhuma tool devolve estas colunas. O servidor só deriva
-- delas o que cada audiência pode ver.
CREATE TABLE payment_alerts (
    payment_id TEXT NOT NULL REFERENCES payments (id),
    kind       TEXT NOT NULL CHECK (kind IN ('new_account', 'recent_disputes', 'suspicious_activity_report')),
    detail     TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (payment_id, kind)
);

CREATE TABLE cases (
    id          TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES customers (id),
    payment_id  TEXT NOT NULL REFERENCES payments (id),
    status      TEXT NOT NULL CHECK (status IN ('open', 'closed')),
    opened_at   TEXT NOT NULL
);

CREATE TABLE case_messages (
    case_id TEXT NOT NULL REFERENCES cases (id),
    seq     INTEGER NOT NULL,
    author  TEXT NOT NULL CHECK (author IN ('customer', 'app')),
    sent_at TEXT NOT NULL,
    text    TEXT NOT NULL,
    PRIMARY KEY (case_id, seq)
);
