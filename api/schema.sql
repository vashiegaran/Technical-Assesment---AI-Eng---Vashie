PRAGMA foreign_keys = ON;

BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS articles (
    id            TEXT PRIMARY KEY NOT NULL,
    title         TEXT NOT NULL CHECK (length(trim(title)) > 0),
    url           TEXT,
    publisher     TEXT,
    author        TEXT,
    published_at  TEXT,
    media_type    TEXT NOT NULL CHECK (media_type IN ('application/pdf','text/plain','text/html','application/vnd.openxmlformats-officedocument.wordprocessingml.document','application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')),
    file_path     TEXT NOT NULL,
    content_hash  TEXT UNIQUE CHECK (
        content_hash IS NULL OR (
            length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*'
        )
    ),
    clean_text    TEXT,
    summary       TEXT,
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending','processing','completed','failed')),
    error         TEXT,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    source_kind   TEXT NOT NULL DEFAULT 'file' CHECK (source_kind IN ('file','url','seed')),
    normalized_url TEXT,
    ingestion_stage TEXT CHECK (ingestion_stage IN ('preparing','deduplicating','chunking','extracting','indexing','saving')),
    deletion_requested INTEGER NOT NULL DEFAULT 0 CHECK (deletion_requested IN (0,1)),
    upload_owned INTEGER NOT NULL DEFAULT 0 CHECK (upload_owned IN (0,1)),
    CHECK (status <> 'completed' OR content_hash IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS chunks (
    id           TEXT PRIMARY KEY NOT NULL,
    article_id   TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    position     INTEGER NOT NULL CHECK (position >= 0),
    text         TEXT NOT NULL,
    token_count  INTEGER NOT NULL CHECK (token_count > 0),
    UNIQUE (article_id, position)
);

CREATE TABLE IF NOT EXISTS communities (
    id       INTEGER PRIMARY KEY,
    title    TEXT,
    summary  TEXT,
    size     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS entities (
    id               TEXT PRIMARY KEY NOT NULL,
    name             TEXT NOT NULL,
    normalized_name  TEXT NOT NULL UNIQUE,
    type             TEXT NOT NULL CHECK (type IN
                     ('COMPANY','PERSON','PRODUCT','TECHNOLOGY','ORGANIZATION','LOCATION','EVENT','POLICY')),
    description      TEXT,
    wikidata_id      TEXT UNIQUE,
    aliases          TEXT,
    image_url        TEXT,
    pagerank         REAL NOT NULL DEFAULT 0,
    community_id     INTEGER REFERENCES communities(id) ON DELETE SET NULL,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS chunk_entities (
    chunk_id   TEXT NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    entity_id  TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    PRIMARY KEY (chunk_id, entity_id)
);

CREATE TABLE IF NOT EXISTS relationships (
    id           TEXT PRIMARY KEY NOT NULL,
    source_id    TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    target_id    TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    type         TEXT NOT NULL,
    description  TEXT,
    confidence   REAL NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    occurred_at  TEXT,
    source       TEXT NOT NULL DEFAULT 'llm' CHECK (source IN ('llm','wikidata')),
    chunk_id     TEXT REFERENCES chunks(id) ON DELETE CASCADE,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    CHECK (source_id <> target_id),
    CHECK (source = 'wikidata' OR chunk_id IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS events (
    id             TEXT PRIMARY KEY NOT NULL,
    date           TEXT NOT NULL,
    precision      TEXT NOT NULL CHECK (precision IN ('day','month','year')),
    what           TEXT NOT NULL,
    importance     INTEGER NOT NULL CHECK (importance BETWEEN 0 AND 100),
    source_count   INTEGER NOT NULL DEFAULT 0,
    article_count  INTEGER NOT NULL DEFAULT 0,
    conflicts      TEXT,
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS event_entities (
    event_id   TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    entity_id  TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    PRIMARY KEY (event_id, entity_id)
);

CREATE TABLE IF NOT EXISTS event_sources (
    event_id       TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    chunk_id       TEXT NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    date_text      TEXT,
    reported_date  TEXT NOT NULL,
    precision      TEXT NOT NULL CHECK (precision IN ('day','month','year')),
    what           TEXT NOT NULL,
    importance     INTEGER NOT NULL,
    PRIMARY KEY (event_id, chunk_id)
);

CREATE TABLE IF NOT EXISTS wikidata_cache (
    query        TEXT PRIMARY KEY NOT NULL,
    wikidata_id  TEXT,
    payload      TEXT,
    fetched_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS conversations (
    id          TEXT PRIMARY KEY NOT NULL,
    title       TEXT,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS messages (
    id               TEXT PRIMARY KEY NOT NULL,
    conversation_id  TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role             TEXT NOT NULL CHECK (role IN ('user','assistant')),
    content          TEXT NOT NULL,
    summary          TEXT,
    metadata         TEXT,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS agent_traces (
    id              TEXT PRIMARY KEY NOT NULL,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    request_id      TEXT NOT NULL,
    sequence        INTEGER NOT NULL CHECK (sequence >= 0),
    node            TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('completed','failed','cancelled')),
    input_json      TEXT NOT NULL,
    output_json     TEXT,
    elapsed_ms      INTEGER CHECK (elapsed_ms IS NULL OR elapsed_ms >= 0),
    error_code      TEXT,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE (request_id, sequence)
);

CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY NOT NULL,
    value  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_articles_status        ON articles(status, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_articles_normalized_url ON articles(normalized_url);
CREATE INDEX IF NOT EXISTS idx_chunks_article         ON chunks(article_id);
CREATE INDEX IF NOT EXISTS idx_chunk_entities_entity  ON chunk_entities(entity_id);
CREATE INDEX IF NOT EXISTS idx_rel_source             ON relationships(source_id);
CREATE INDEX IF NOT EXISTS idx_rel_target             ON relationships(target_id);
CREATE INDEX IF NOT EXISTS idx_rel_chunk              ON relationships(chunk_id);
CREATE INDEX IF NOT EXISTS idx_entities_community     ON entities(community_id);
CREATE INDEX IF NOT EXISTS idx_messages_conversation  ON messages(conversation_id, created_at);
CREATE INDEX IF NOT EXISTS idx_agent_traces_request ON agent_traces(request_id, sequence);
CREATE INDEX IF NOT EXISTS idx_events_date            ON events(date);
CREATE INDEX IF NOT EXISTS idx_event_entities_entity  ON event_entities(entity_id, event_id);
CREATE INDEX IF NOT EXISTS idx_event_sources_chunk    ON event_sources(chunk_id);

PRAGMA user_version = 5;

COMMIT;