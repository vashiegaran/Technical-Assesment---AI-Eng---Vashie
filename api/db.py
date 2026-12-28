from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import threading

from api.config import DATABASE_PATH, PROVIDER_MODELS, SCHEMA_PATH, default_provider, default_settings


_WRITE_LOCK = threading.Lock()
_CATALOG_QUERY = """SELECT type, name, tbl_name, sql FROM sqlite_master
    WHERE name NOT LIKE 'sqlite_%' AND sql IS NOT NULL
    ORDER BY type, name"""


class IncompatibleDatabaseError(RuntimeError):
    pass


def _connect(database_path: Path, *, create: bool = False) -> sqlite3.Connection:
    location = database_path if create else f"{database_path.resolve().as_uri()}?mode=rw"
    connection = sqlite3.connect(location, uri=not create, check_same_thread=False)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
    except BaseException:
        connection.close()
        raise
    return connection


def _catalog(connection: sqlite3.Connection) -> list[tuple]:
    return [tuple(row) for row in connection.execute(_CATALOG_QUERY)]


def _reference_schema(schema: str) -> tuple[int, list[tuple]]:
    with closing(sqlite3.connect(":memory:")) as reference:
        reference.executescript(schema)
        return reference.execute("PRAGMA user_version").fetchone()[0], _catalog(reference)


def _v3_schema(schema: str) -> str:
    return (_v4_schema(schema)
            .replace("    ingestion_stage TEXT CHECK (ingestion_stage IN ('preparing','deduplicating','chunking','extracting','indexing','saving')),\n", "")
            .replace("    deletion_requested INTEGER NOT NULL DEFAULT 0 CHECK (deletion_requested IN (0,1)),\n", "")
            .replace("    upload_owned INTEGER NOT NULL DEFAULT 0 CHECK (upload_owned IN (0,1)),\n", "")
            .replace("PRAGMA user_version = 4;", "PRAGMA user_version = 3;"))


def _v4_schema(schema: str) -> str:
    start = schema.index("CREATE TABLE IF NOT EXISTS agent_traces (")
    end = schema.index("\n\nCREATE TABLE IF NOT EXISTS settings", start)
    return (schema[:start] + schema[end + 2:]
            .replace("CREATE INDEX IF NOT EXISTS idx_agent_traces_request ON agent_traces(request_id, sequence);\n", "")
            .replace("PRAGMA user_version = 5;", "PRAGMA user_version = 4;"))


def _v2_schema(schema: str) -> str:
    return (_v3_schema(schema).replace("'text/html','application/vnd.openxmlformats-officedocument.wordprocessingml.document','application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'", "'text/html'")
            .replace("PRAGMA user_version = 3;", "PRAGMA user_version = 2;"))


def _legacy_schema(schema: str) -> str:
    return (_v2_schema(schema).replace("    source_kind   TEXT NOT NULL DEFAULT 'file' CHECK (source_kind IN ('file','url','seed')),\n", "")
            .replace("    normalized_url TEXT,\n", "")
            .replace("CREATE UNIQUE INDEX IF NOT EXISTS idx_articles_normalized_url ON articles(normalized_url);\n", "")
            .replace("PRAGMA user_version = 2;", "PRAGMA user_version = 1;"))


def _migrate_v1(connection: sqlite3.Connection) -> None:
    connection.execute("ALTER TABLE articles ADD COLUMN source_kind TEXT NOT NULL DEFAULT 'file' CHECK (source_kind IN ('file','url','seed'))")
    connection.execute("ALTER TABLE articles ADD COLUMN normalized_url TEXT")
    connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_articles_normalized_url ON articles(normalized_url)")
    connection.execute("PRAGMA user_version = 2")


def _migrated_catalog(legacy_schema: str) -> list[tuple]:
    with closing(sqlite3.connect(":memory:")) as reference:
        reference.row_factory = sqlite3.Row
        reference.executescript(legacy_schema)
        _migrate_v1(reference)
        return _catalog(reference)


def _migrate_v2(connection: sqlite3.Connection, schema: str) -> None:
    indexes = [row[0] for row in connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'articles' AND sql IS NOT NULL"
    )]
    create_table = schema.split('CREATE TABLE IF NOT EXISTS articles (', 1)[1].split('\n);', 1)[0]
    connection.execute('CREATE TABLE articles_new (' + create_table + '\n)')
    columns = [row[1] for row in connection.execute('PRAGMA table_info(articles)')]
    names = ', '.join('"' + name.replace('"', '""') + '"' for name in columns)
    connection.execute(f'INSERT INTO articles_new ({names}) SELECT {names} FROM articles')
    connection.execute('DROP TABLE articles')
    connection.execute('ALTER TABLE articles_new RENAME TO articles')
    for index in indexes:
        connection.execute(index)
    connection.execute('PRAGMA user_version = 3')


def _v3_migrated_catalog(schema: str, old_schema: str) -> list[tuple]:
    with closing(sqlite3.connect(':memory:')) as reference:
        reference.row_factory = sqlite3.Row
        reference.executescript(old_schema)
        _migrate_v2(reference, schema)
        return _catalog(reference)


def _migrate_v3(connection: sqlite3.Connection) -> None:
    connection.execute("ALTER TABLE articles ADD COLUMN ingestion_stage TEXT CHECK (ingestion_stage IN ('preparing','deduplicating','chunking','extracting','indexing','saving'))")
    connection.execute("ALTER TABLE articles ADD COLUMN deletion_requested INTEGER NOT NULL DEFAULT 0 CHECK (deletion_requested IN (0,1))")
    connection.execute("ALTER TABLE articles ADD COLUMN upload_owned INTEGER NOT NULL DEFAULT 0 CHECK (upload_owned IN (0,1))")
    connection.execute("PRAGMA user_version = 4")


def _migrate_v4(connection: sqlite3.Connection) -> None:
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    table_start = schema.index("CREATE TABLE IF NOT EXISTS agent_traces (")
    table_end = schema.index("\n\nCREATE TABLE IF NOT EXISTS settings", table_start)
    connection.execute(schema[table_start:table_end].strip())
    index_statement = next(line.strip().removesuffix(";") for line in schema.splitlines()
                           if line.startswith("CREATE INDEX IF NOT EXISTS idx_agent_traces_request "))
    connection.execute(index_statement)
    connection.execute("PRAGMA user_version = 5")


def _v4_migrated_catalog(v3_schema: str, old_schema: str | None = None) -> list[tuple]:
    with closing(sqlite3.connect(':memory:')) as reference:
        reference.row_factory = sqlite3.Row
        reference.executescript(old_schema or v3_schema)
        if old_schema:
            _migrate_v2(reference, v3_schema)
        _migrate_v3(reference)
        return _catalog(reference)


def _is_v5_catalog(catalog: list[tuple], v4_catalogs: tuple, expected_catalog: list[tuple]) -> bool:
    trace_names = {"agent_traces", "idx_agent_traces_request"}
    trace_catalog = [entry for entry in catalog if entry[1] in trace_names]
    expected_trace = [entry for entry in expected_catalog if entry[1] in trace_names]
    base_catalog = [entry for entry in catalog if entry[1] not in trace_names]
    return trace_catalog == expected_trace and base_catalog in v4_catalogs


def initialize_database(
    database_path: Path = DATABASE_PATH,
    *,
    environment: Mapping[str, str] | None = None,
) -> None:
    database_path = Path(database_path)
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    expected_version, expected_catalog = _reference_schema(schema)
    v4_schema = _v4_schema(schema)
    v4_version, v4_catalog = _reference_schema(v4_schema)
    v3_schema = _v3_schema(schema)
    _, v3_catalog = _reference_schema(v3_schema)
    legacy_schema = _legacy_schema(schema)
    legacy_version, legacy_catalog = _reference_schema(legacy_schema)
    migrated_catalog = _migrated_catalog(legacy_schema)
    v2_schema = _v2_schema(schema)
    _, v2_catalog = _reference_schema(v2_schema)
    v3_migrated_catalog = _v3_migrated_catalog(v3_schema, v2_schema)
    v4_catalogs = (v4_catalog, _v4_migrated_catalog(v3_schema),
                   _v4_migrated_catalog(v3_schema, v2_schema))
    database_path.parent.mkdir(parents=True, exist_ok=True)

    with _WRITE_LOCK, closing(_connect(database_path, create=True)) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        catalog = _catalog(connection)
        is_empty = version == 0 and not catalog
        is_legacy = version == legacy_version and catalog == legacy_catalog
        is_v2 = version == 2 and catalog in (v2_catalog, migrated_catalog)
        is_v3 = version == 3 and catalog in (v3_catalog, v3_migrated_catalog)
        is_v4 = version == v4_version and catalog in v4_catalogs
        is_current = version == expected_version and _is_v5_catalog(catalog, v4_catalogs, expected_catalog)
        if not is_empty and not is_legacy and not is_v2 and not is_v3 and not is_v4 and not is_current:
            raise IncompatibleDatabaseError(
                f"Database schema at {database_path} does not match the current schema; "
                "no migration or reset was performed."
            )

        if is_legacy or is_v2 or is_v3:
            connection.execute('PRAGMA foreign_keys = OFF')
            try:
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    if is_legacy:
                        _migrate_v1(connection)
                    if is_legacy or is_v2:
                        _migrate_v2(connection, v3_schema)
                    _migrate_v3(connection)
                    if _catalog(connection) not in v4_catalogs or connection.execute('PRAGMA foreign_key_check').fetchone():
                        raise IncompatibleDatabaseError("Migration produced an incompatible schema or foreign key violations.")
            finally:
                connection.execute('PRAGMA foreign_keys = ON')

        if is_v4 or is_legacy or is_v2 or is_v3:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                _migrate_v4(connection)
                if not _is_v5_catalog(_catalog(connection), v4_catalogs, expected_catalog) or connection.execute('PRAGMA foreign_key_check').fetchone():
                    raise IncompatibleDatabaseError("Migration produced an incompatible schema or foreign key violations.")

        journal_mode = connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if journal_mode.lower() != "wal":
            raise RuntimeError(f"Could not enable WAL mode for database at {database_path}.")
        if is_empty:
            connection.executescript(schema)

        with connection:
            provider_row = connection.execute(
                "SELECT value FROM settings WHERE key = ?", ("llm_provider",)
            ).fetchone()
            provider = provider_row["value"] if provider_row else default_provider(environment)
            if provider not in PROVIDER_MODELS:
                raise ValueError(f"Unknown saved LLM provider: {provider!r}")
            connection.executemany(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                default_settings(provider).items(),
            )


@contextmanager
def read_connection(database_path: Path = DATABASE_PATH) -> Iterator[sqlite3.Connection]:
    with closing(_connect(Path(database_path))) as connection:
        try:
            connection.execute("PRAGMA query_only = ON")
            yield connection
        finally:
            if connection.in_transaction:
                connection.rollback()


@contextmanager
def write_transaction(database_path: Path = DATABASE_PATH) -> Iterator[sqlite3.Connection]:
    with _WRITE_LOCK, closing(_connect(Path(database_path))) as connection:
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise