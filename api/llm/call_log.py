from datetime import datetime, timezone
import json
from pathlib import Path
import threading
from typing import Any

from api.config import LLM_LOG_PATH


_LOG_LOCK = threading.Lock()


class CallLog:
    def __init__(self, path: Path = LLM_LOG_PATH, *, max_bytes: int = 10 * 1024 * 1024, backups: int = 3) -> None:
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.backups = backups

    def write(self, entry: dict[str, Any]) -> None:
        payload = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **entry}
        line = (json.dumps(payload, ensure_ascii=True, separators=(",", ":")) + "\n").encode("utf-8")
        with _LOG_LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size + len(line) > self.max_bytes:
                for index in range(self.backups, 0, -1):
                    source = self.path if index == 1 else self.path.with_name(f"{self.path.name}.{index - 1}")
                    destination = self.path.with_name(f"{self.path.name}.{index}")
                    if source.exists():
                        source.replace(destination)
            with self.path.open("ab") as logfile:
                logfile.write(line)