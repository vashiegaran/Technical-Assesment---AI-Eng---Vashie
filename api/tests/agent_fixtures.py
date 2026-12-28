from datetime import date
from pathlib import Path
import re
import zlib

from api.db import initialize_database, write_transaction
from api.ingest.entities import normalize_name


class FakeWorker:
    def __init__(self, *, chunk_results=None, derived_results=None):
        self.chunk_results = chunk_results or {}
        self.derived_results = derived_results or {}
        self.calls = []
        self.raise_error = False

    def status(self):
        return {"ready": True, "running": True, "starting": False, "error": None}

    def search_chunks(self, query, mode="dense", limit=10):
        self.calls.append(("chunks", query, mode, limit))
        if self.raise_error:
            raise RuntimeError("Chunk index is not ready.")
        result = self.chunk_results.get(("chunks", mode), self.chunk_results.get(mode, []))
        return list(result[:limit])

    def search_derived(self, query, kind=None, mode="dense", limit=10):
        self.calls.append(("derived", query, kind, mode, limit))
        if self.raise_error:
            raise RuntimeError("Derived index is not ready.")
        result = self.derived_results.get(("derived", kind), self.derived_results.get(kind, []))
        return list(result[:limit])


class FakeLLM:
    is_mock = False

    def __init__(self, *, json_scripts=None, text_scripts=None, stream_scripts=None):
        self.json_scripts = {key: list(value) for key, value in (json_scripts or {}).items()}
        self.text_scripts = {key: list(value) for key, value in (text_scripts or {}).items()}
        self.stream_scripts = {key: list(value) for key, value in (stream_scripts or {}).items()}
        self.calls = []

    @staticmethod
    def _take(scripts, node, schema=None):
        queue = scripts.get(node)
        if not queue:
            raise AssertionError(f"No scripted LLM response for {node}.")
        result = queue.pop(0)
        if isinstance(result, BaseException):
            raise result
        if schema is not None and isinstance(result, dict):
            return schema.model_validate(result)
        return result

    def json(self, *, role, system, user, schema, node):
        self.calls.append((node, role, user))
        return self._take(self.json_scripts, node, schema)

    def text(self, *, role, system, user, node):
        self.calls.append((node, role, user))
        return self._take(self.text_scripts, node)

    def stream(self, *, role, system, user, node):
        self.calls.append((node, role, user))
        result = self._take(self.stream_scripts, node)
        yield from result


class FakeModels:
    def __init__(self):
        self.fail_rerank = False
        self.fail_embed = False
        self.calls = []

    @staticmethod
    def _tokens(text):
        return {token for token in re.findall(r"\b\w+\b", text.casefold()) if len(token) >= 3}

    def rerank(self, query, texts):
        self.calls.append(("rerank", query, list(texts)))
        if self.fail_rerank:
            return None
        query_tokens = self._tokens(query)
        return [float(len(query_tokens & self._tokens(text)) - 1) for text in texts]

    def embed(self, texts):
        self.calls.append(("embed", list(texts)))
        if self.fail_embed:
            return None
        vectors = []
        for text in texts:
            vector = [0.0] * 64
            for token in self._tokens(text):
                vector[zlib.crc32(token.encode("utf-8")) % len(vector)] += 1.0
            norm = sum(value * value for value in vector) ** 0.5
            vectors.append([value / norm for value in vector] if norm else vector)
        return vectors


def build_fixture_db(folder: Path) -> Path:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    database_path = folder / "app.db"
    initialize_database(database_path)

    communities = [
        (1, "US–China chip restrictions", "Restrictions involving chip companies." , 2),
        (2, "Malaysia data centres", "Data-centre projects in Malaysia.", 3),
        (3, "Misc", "Other companies.", 1),
    ]
    entities = [
        ("e-ctrl", "US Export Controls", "POLICY", 0.30, 1, None),
        ("e-nv", "Nvidia", "COMPANY", 0.40, 1, '["NVIDIA","Nvidia Corp"]'),
        ("e-ytl", "YTL", "COMPANY", 0.20, 2, None),
        ("e-my", "Malaysia", "LOCATION", 0.25, 2, None),
        ("e-grid", "Johor power grid", "ORGANIZATION", 0.10, 2, None),
        ("e-old", "Old Corp", "COMPANY", 0.05, 3, None),
    ]
    articles = [
        ("a1", "Export restrictions", "2023-10-20", "1" * 64, 0),
        ("a2", "Nvidia deployment", "2025-05-28", "2" * 64, 0),
        ("a3", "YTL deliveries", "2025-06-20", "3" * 64, 0),
        ("a4", "Malaysia operations", "2025-07-02", "4" * 64, 0),
        ("a5", "YTL partnership", "2025-04-10", "5" * 64, 0),
        ("a6", "Undated Nvidia report", None, "6" * 64, 0),
        ("a7", "Deleted report", "2025-01-01", "7" * 64, 1),
    ]
    chunks = [
        ("c40", "a1", 0, "US restricts Nvidia A800 and H800 exports to China."),
        ("c41", "a2", 0, "Nvidia paused a Johor GPU deployment after the April licence requirement."),
        ("c52", "a3", 0, "YTL said GPU deliveries to its Johor site slowed after the April rule."),
        ("c60", "a5", 0, "Nvidia partnered with YTL on a Johor data centre."),
        ("c71", "a4", 0, "YTL operates data centres in Malaysia."),
        ("c77", "a4", 1, "Johor grid capacity limited YTL's GPU cluster ramp-up."),
        ("c90", "a6", 0, "Nvidia entered a partnership with Old Corp."),
        ("c99", "a7", 0, "Deleted article evidence about Nvidia."),
    ]

    with write_transaction(database_path) as connection:
        connection.executemany("INSERT INTO communities (id,title,summary,size) VALUES (?,?,?,?)", communities)
        connection.executemany(
            "INSERT INTO entities (id,name,normalized_name,type,pagerank,community_id,aliases) VALUES (?,?,?,?,?,?,?)",
            [(entity_id, name, normalize_name(name), kind, pagerank, community_id, aliases)
             for entity_id, name, kind, pagerank, community_id, aliases in entities],
        )
        connection.executemany(
            "INSERT INTO articles (id,title,published_at,media_type,file_path,content_hash,status,deletion_requested) "
            "VALUES (?,?,?,'text/plain','fixture.txt',?,'completed',?)",
            articles,
        )
        connection.executemany(
            "INSERT INTO chunks (id,article_id,position,text,token_count) VALUES (?,?,?,?,1)", chunks
        )
        connection.executemany(
            "INSERT INTO relationships (id,source_id,target_id,type,confidence,occurred_at,source,chunk_id) "
            "VALUES (?,?,?,?,?,?,?,?)",
            [
                ("r1", "e-ctrl", "e-nv", "RESTRICTS", 0.92, "2023-10", "llm", "c40"),
                ("r2", "e-nv", "e-ytl", "PARTNERED_WITH", 0.90, "2025-04", "llm", "c60"),
                ("r3", "e-ytl", "e-my", "OPERATES_IN", 0.88, None, "llm", "c71"),
                ("r4", "e-ytl", "e-grid", "CONSTRAINED_BY", 0.81, None, "llm", "c77"),
                ("r5", "e-nv", "e-old", "PARTNERED_WITH", 0.70, None, "llm", "c90"),
                ("r6", "e-old", "e-my", "OPERATES_IN", 0.50, None, "wikidata", None),
            ],
        )
        connection.executemany(
            "INSERT INTO chunk_entities (chunk_id,entity_id) VALUES (?,?)",
            [
                ("c40", "e-ctrl"), ("c40", "e-nv"), ("c41", "e-nv"), ("c41", "e-ytl"),
                ("c52", "e-ytl"), ("c60", "e-nv"), ("c60", "e-ytl"), ("c71", "e-ytl"),
                ("c71", "e-my"), ("c77", "e-ytl"), ("c77", "e-grid"), ("c90", "e-nv"),
            ],
        )
        events = [
            ("ev1", "2023-10", "month", "US restricts A800/H800 exports", 90, 1, 1),
            ("ev2", "2025-04", "month", "US requires licences for H20 exports", 95, 1, 1),
            ("ev3", "2025-06", "month", "YTL reports slower Johor deliveries", 70, 1, 1),
        ]
        connection.executemany(
            "INSERT INTO events (id,date,precision,what,importance,source_count,article_count) VALUES (?,?,?,?,?,?,?)",
            events,
        )
        connection.executemany(
            "INSERT INTO event_entities (event_id,entity_id) VALUES (?,?)",
            [("ev1", "e-ctrl"), ("ev1", "e-nv"), ("ev2", "e-ctrl"), ("ev2", "e-nv"),
             ("ev3", "e-ytl"), ("ev3", "e-nv")],
        )
        connection.executemany(
            "INSERT INTO event_sources (event_id,chunk_id,date_text,reported_date,precision,what,importance) "
            "VALUES (?,?,?,?,?,?,?)",
            [("ev1", "c40", "2023-10", "2023-10", "month", "US restricts A800/H800 exports", 90),
             ("ev2", "c41", "2025-04", "2025-04", "month", "US requires licences for H20 exports", 95),
             ("ev3", "c52", "2025-06", "2025-06", "month", "YTL reports slower Johor deliveries", 70)],
        )
    return database_path