-- Base de conhecimento do gerente (ADR 0009). A audiência é por trecho, e o
-- trecho restricted existe só para que a garantia de que nada restrito sai
-- tenha o que provar.

CREATE TABLE guidance_passages (
    id       TEXT PRIMARY KEY CHECK (id GLOB 'gdn_[A-Za-z0-9]*'),
    audience TEXT NOT NULL CHECK (audience IN ('customer', 'manager', 'restricted')),
    title    TEXT NOT NULL,
    text     TEXT NOT NULL
);

-- Índice com conteúdo externo: o texto fica uma vez só, em guidance_passages,
-- e o índice guarda os termos. A audiência fica fora do índice para não virar
-- termo pesquisável; o filtro é feito no JOIN com a tabela.
-- remove_diacritics 2 faz "devolucao" encontrar "Devolução", inclusive nas
-- letras com mais de um acento combinado.
CREATE VIRTUAL TABLE guidance_fts USING fts5(
    title,
    text,
    content = 'guidance_passages',
    content_rowid = 'rowid',
    tokenize = 'unicode61 remove_diacritics 2'
);

-- Os triggers mantêm o índice igual à tabela, em vez de depender de quem grava
-- lembrar de atualizar os dois.
CREATE TRIGGER guidance_passages_ai AFTER INSERT ON guidance_passages
BEGIN
    INSERT INTO guidance_fts (rowid, title, text) VALUES (new.rowid, new.title, new.text);
END;

CREATE TRIGGER guidance_passages_ad AFTER DELETE ON guidance_passages
BEGIN
    INSERT INTO guidance_fts (guidance_fts, rowid, title, text) VALUES ('delete', old.rowid, old.title, old.text);
END;

CREATE TRIGGER guidance_passages_au AFTER UPDATE ON guidance_passages
BEGIN
    INSERT INTO guidance_fts (guidance_fts, rowid, title, text) VALUES ('delete', old.rowid, old.title, old.text);
    INSERT INTO guidance_fts (rowid, title, text) VALUES (new.rowid, new.title, new.text);
END;
