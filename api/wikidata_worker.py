import math
from pathlib import Path
import threading

from api.db import read_connection
from api.wikimedia import WikimediaError, enrich_entities


class WikidataWorker:
    def __init__(self, database_path: Path, *, enrich=enrich_entities, poll_interval=5.0):
        if not math.isfinite(poll_interval) or poll_interval <= 0:
            raise ValueError("poll_interval must be finite and positive.")
        self.database_path = Path(database_path).resolve()
        self.enrich = enrich
        self.poll_interval = poll_interval
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._running = False
        self._error = None

    def start(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._running = True
            self._error = None
            self._thread = threading.Thread(target=self._run, name="wikidata-worker", daemon=True)
            self._thread.start()

    def stop(self):
        if self._thread is threading.current_thread():
            raise RuntimeError("Wikidata worker cannot join itself.")
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join()

    def status(self):
        with read_connection(self.database_path) as connection:
            setting = connection.execute("SELECT value FROM settings WHERE key = 'use_wikidata'").fetchone()
            queued = connection.execute(
                "SELECT COUNT(*) FROM entities WHERE wikidata_id IS NULL AND NOT EXISTS "
                "(SELECT 1 FROM wikidata_cache WHERE query = 'entity:' || entities.id)"
            ).fetchone()[0]
            linked = connection.execute("SELECT COUNT(*) FROM entities WHERE wikidata_id IS NOT NULL").fetchone()[0]
        with self._lock:
            running = self._running
            error = self._error
        return {"running": running, "enabled": setting is None or setting[0] == "true",
                "queued": queued, "linked": linked, "error": error}

    def _run(self):
        error = None
        try:
            while not self._stop.is_set():
                with read_connection(self.database_path) as connection:
                    setting = connection.execute("SELECT value FROM settings WHERE key = 'use_wikidata'").fetchone()
                if setting is None or setting[0] == "true":
                    try:
                        self.enrich(self.database_path, should_stop=self._stop.is_set, limit=1)
                        error = None
                    except WikimediaError as exception:
                        error = f"{exception} Queued entities will be retried."
                    except Exception:
                        error = "Wikidata enrichment failed; queued entities will be retried."
                    with self._lock:
                        self._error = error
                self._stop.wait(self.poll_interval)
        finally:
            with self._lock:
                self._running = False
                self._error = error