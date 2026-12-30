"""Export the local database, vector index and uploads to seed/, or restore them on a fresh clone.

    python scripts/seed.py export    # stop the API first
    python scripts/seed.py restore   # refuses if data/app.db already exists; --if-empty skips quietly
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import socket
import sqlite3
import sys

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = "manifest.json"
COUNTED_TABLES = ("articles", "chunks", "entities", "relationships", "communities", "events")


class SeedError(Exception):
    pass


def api_is_running(port: int = 8000) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def export_seed(data_dir: Path, seed_dir: Path) -> dict:
    database = data_dir / "app.db"
    if not database.is_file():
        raise SeedError(f"{database} not found.")
    staging = seed_dir.with_name(seed_dir.name + ".tmp")
    if staging.exists():
        shutil.rmtree(staging)
    (staging / "uploads").mkdir(parents=True)
    target_path = staging / "app.db"

    with closing(sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)) as source, \
            closing(sqlite3.connect(target_path)) as target:
        source.backup(target)
        target.execute("PRAGMA foreign_keys = ON")
        unfinished = target.execute(
            "SELECT COUNT(*) FROM articles WHERE status <> 'completed' OR deletion_requested = 1").fetchone()[0]
        if unfinished:
            raise SeedError(f"{unfinished} article(s) are not completed. Finish, retry or delete them first.")
        # Chat history and provider settings belong to the machine, not the dataset.
        target.execute("DELETE FROM conversations")
        target.execute("DELETE FROM settings")
        copied = 0
        for article_id, file_path, owned in target.execute("SELECT id, file_path, upload_owned FROM articles").fetchall():
            name = Path(file_path).name
            if owned and (data_dir / "uploads" / name).is_file():
                shutil.copy2(data_dir / "uploads" / name, staging / "uploads" / name)
                target.execute("UPDATE articles SET file_path = ? WHERE id = ?", (f"uploads/{name}", article_id))
                copied += 1
            elif owned:
                target.execute("UPDATE articles SET upload_owned = 0 WHERE id = ?", (article_id,))
        target.commit()
        counts = {table: target.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in COUNTED_TABLES}
        schema_version = target.execute("PRAGMA user_version").fetchone()[0]
        target.execute("PRAGMA journal_mode = DELETE")
        target.execute("VACUUM")

    index = data_dir / "qdrant"
    if not index.is_dir():
        raise SeedError(f"{index} not found.")
    shutil.copytree(index, staging / "qdrant", ignore=shutil.ignore_patterns(".lock"))

    manifest = {"created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "schema_version": schema_version, "counts": counts, "uploads": copied}
    (staging / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    if seed_dir.exists():
        shutil.rmtree(seed_dir)
    staging.rename(seed_dir)
    return manifest


def restore_seed(seed_dir: Path, data_dir: Path) -> dict:
    manifest_path = seed_dir / MANIFEST
    if not manifest_path.is_file():
        raise SeedError(f"No seed found at {seed_dir}.")
    if (data_dir / "app.db").exists():
        raise SeedError(f"{data_dir / 'app.db'} already exists. Move or delete the data folder to restore the seed.")
    if (data_dir / "qdrant").exists():
        raise SeedError(f"{data_dir / 'qdrant'} already exists. Move or delete the data folder to restore the seed.")

    data_dir.mkdir(parents=True, exist_ok=True)
    uploads = data_dir / "uploads"
    uploads.mkdir(exist_ok=True)
    for file in (seed_dir / "uploads").glob("*"):
        shutil.copy2(file, uploads / file.name)
    shutil.copytree(seed_dir / "qdrant", data_dir / "qdrant")
    shutil.copy2(seed_dir / "app.db", data_dir / "app.db")
    with closing(sqlite3.connect(data_dir / "app.db")) as connection:
        for article_id, file_path in connection.execute(
                "SELECT id, file_path FROM articles WHERE file_path LIKE 'uploads/%'").fetchall():
            connection.execute("UPDATE articles SET file_path = ? WHERE id = ?",
                               (str((uploads / Path(file_path).name).resolve()), article_id))
        connection.commit()
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("export", "restore"))
    parser.add_argument("--if-empty", action="store_true", help="restore: do nothing if data/app.db exists")
    parser.add_argument("--data", type=Path, default=ROOT / "data")
    parser.add_argument("--seed", type=Path, default=ROOT / "seed")
    args = parser.parse_args(argv)
    try:
        if args.command == "export":
            if api_is_running():
                raise SeedError("The API is running on port 8000. Stop it first so the index is not locked.")
            manifest = export_seed(args.data, args.seed)
            print(f"Exported to {args.seed}: {manifest['counts']}, {manifest['uploads']} upload(s).")
        else:
            if args.if_empty and ((args.data / "app.db").exists() or not (args.seed / MANIFEST).is_file()):
                print("Seed restore skipped (data exists or no seed present).")
                return 0
            manifest = restore_seed(args.seed, args.data)
            print(f"Restored seed: {manifest['counts']}.")
    except SeedError as error:
        print(f"seed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
