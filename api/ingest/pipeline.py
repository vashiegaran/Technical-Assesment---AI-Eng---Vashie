from dataclasses import dataclass
from pathlib import Path

from api.config import DATABASE_PATH
from api.db import read_connection, write_transaction
from api.ingest.prepare import prepare_document
from api.ingest.quality import DocumentQualityError


class ArticleStateError(RuntimeError):
    pass


@dataclass(frozen=True)
class PreparationOutcome:
    article_id: str
    duplicate_of: str | None = None


def prepare_article(article_id: str, *, database_path: Path = DATABASE_PATH) -> PreparationOutcome:
    with read_connection(database_path) as connection:
        article = connection.execute(
            "SELECT id, file_path, media_type, status, content_hash, updated_at FROM articles WHERE id = ?",
            (article_id,),
        ).fetchone()
    if article is None:
        raise ArticleStateError("Article does not exist.")
    if article["status"] != "pending":
        raise ArticleStateError("Only pending articles can be prepared.")

    try:
        document = prepare_document(Path(article["file_path"]), article["media_type"])
    except DocumentQualityError as error:
        with write_transaction(database_path) as connection:
            current = connection.execute(
                "SELECT id, file_path, media_type, status, content_hash, updated_at FROM articles WHERE id = ?",
                (article_id,),
            ).fetchone()
            if current is None or tuple(current) != tuple(article):
                raise ArticleStateError("Article changed while it was being prepared.") from error
            if current["content_hash"] is None:
                connection.execute(
                    "UPDATE articles SET status = 'failed', error = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?",
                    (str(error), article_id),
                )
        raise

    with write_transaction(database_path) as connection:
        current = connection.execute(
            "SELECT id, file_path, media_type, status, content_hash, updated_at FROM articles WHERE id = ?",
            (article_id,),
        ).fetchone()
        if current is None or tuple(current) != tuple(article):
            raise ArticleStateError("Article changed while it was being prepared.")
        if current["content_hash"] is not None and current["content_hash"] != document.content_hash:
            raise ArticleStateError("Article content changed after its hash was reserved.")
        duplicate = connection.execute(
            "SELECT id FROM articles WHERE content_hash = ? AND id <> ?",
            (document.content_hash, article_id),
        ).fetchone()
        if duplicate:
            connection.execute(
                "UPDATE articles SET status = 'failed', error = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?",
                (f"Duplicate of {duplicate['id']}", article_id),
            )
            return PreparationOutcome(article_id, duplicate_of=duplicate["id"])
        connection.execute(
            "UPDATE articles SET content_hash = ?, clean_text = ?, error = NULL, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?",
            (document.content_hash, document.clean_text, article_id),
        )
    return PreparationOutcome(article_id)