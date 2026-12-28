from contextlib import asynccontextmanager
import asyncio
import codecs
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from api.config import DATABASE_PATH, DATA_DIRECTORY
from api.dashboard import get_graph, get_health, list_documents
from api.db import initialize_database, write_transaction
from api.ingest.extract import DOCX_MEDIA_TYPE, XLSX_MEDIA_TYPE, DocumentExtractionError, MissingParserError, extract_document
from api.ingest.worker import IngestionWorker
from api.wikidata_worker import WikidataWorker


MAX_UPLOAD_SIZE = 10 * 1024 * 1024
MEDIA_TYPES = {".txt": "text/plain", ".pdf": "application/pdf", ".html": "text/html", ".htm": "text/html",
               ".docx": DOCX_MEDIA_TYPE, ".xlsx": XLSX_MEDIA_TYPE}
ALLOWED_ORIGINS = ["http://localhost:3000", "http://localhost:3100"]


def create_app(*, database_path: Path = DATABASE_PATH, upload_directory: Path = DATA_DIRECTORY / "uploads",
               index_directory: Path = DATA_DIRECTORY / "qdrant", enable_ingestion: bool = True,
               worker_factory=IngestionWorker, enable_enrichment: bool = False,
               enrichment_worker_factory=WikidataWorker) -> FastAPI:
    database_path = Path(database_path)
    upload_directory = Path(upload_directory)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        initialize_database(database_path)
        worker = worker_factory(database_path, Path(index_directory)) if enable_ingestion else None
        enrichment_worker = enrichment_worker_factory(database_path) if enable_enrichment else None
        app.state.ingestion_worker = worker
        app.state.wikidata_worker = enrichment_worker
        try:
            if worker is not None:
                worker.upload_directory = upload_directory.resolve()
                worker.start()
            if enrichment_worker is not None:
                enrichment_worker.start()
            yield
        finally:
            if enrichment_worker is not None:
                await asyncio.to_thread(enrichment_worker.stop)
            if worker is not None:
                await asyncio.to_thread(worker.stop)

    app = FastAPI(title="Tech News GraphRAG", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=ALLOWED_ORIGINS,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type"],
    )

    @app.middleware("http")
    async def restrict_write_origin(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.method not in ("GET", "HEAD", "OPTIONS") and origin and origin not in ALLOWED_ORIGINS:
            return JSONResponse(status_code=403, content={"detail": "Origin not allowed."})
        return await call_next(request)

    @app.get("/api/health")
    def health() -> dict:
        result = get_health(database_path=database_path)
        worker = app.state.ingestion_worker
        result["ingestion"] = worker.status() if worker is not None else None
        if worker is not None and result["ingestion"]["error"]:
            result["status"] = "degraded"
        enrichment_worker = app.state.wikidata_worker
        result["wikidata"] = enrichment_worker.status() if enrichment_worker is not None else None
        return result

    @app.get("/api/documents")
    def documents(status: str | None = None, search: str | None = Query(None, max_length=200),
                  limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)) -> dict:
        try:
            return list_documents(database_path=database_path, status=status, search=search, limit=limit, offset=offset)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    def request_document_operation(article_id: str, operation: str) -> dict:
        with write_transaction(database_path) as connection:
            article = connection.execute("SELECT status, deletion_requested FROM articles WHERE id = ?", (article_id,)).fetchone()
            if article is None:
                raise HTTPException(status_code=404, detail="Document not found.")
            if article["deletion_requested"] or article["status"] == "processing":
                raise HTTPException(status_code=409, detail="Document has a conflicting operation.")
            if operation == "retry" and (article["status"] != "failed" or connection.execute(
                    "SELECT 1 FROM chunks WHERE article_id = ? LIMIT 1", (article_id,)).fetchone()):
                raise HTTPException(status_code=409, detail="Only failed documents without committed chunks can be retried.")
            worker = app.state.ingestion_worker
            if worker is None or not worker.status().get("ready"):
                raise HTTPException(status_code=503, detail="Ingestion worker is unavailable.")
            if operation == "retry":
                connection.execute("UPDATE articles SET status = 'pending', error = NULL, ingestion_stage = NULL, content_hash = NULL, clean_text = NULL, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?", (article_id,))
                return {"id": article_id, "status": "pending", "deletion_requested": False}
            connection.execute("UPDATE articles SET deletion_requested = 1, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?", (article_id,))
            return {"id": article_id, "status": article["status"], "deletion_requested": True}

    @app.post("/api/documents/{article_id}/retry", status_code=202)
    def retry_document(article_id: str) -> dict:
        return request_document_operation(article_id, "retry")

    @app.post("/api/documents/url", include_in_schema=False)
    def unavailable_url_import() -> None:
        raise HTTPException(status_code=404, detail="Not Found")

    @app.delete("/api/documents/{article_id}", status_code=202)
    def delete_document(article_id: str) -> dict:
        return request_document_operation(article_id, "delete")

    @app.get("/api/graph")
    def graph(limit: int = Query(300, ge=1, le=300)) -> dict:
        return get_graph(database_path=database_path, limit=limit)

    @app.post("/api/documents", status_code=202)
    async def upload_document(file: UploadFile = File(...)) -> dict:
        filename = Path((file.filename or "").replace("\\", "/")).name
        suffix = Path(filename).suffix.lower()
        if suffix not in MEDIA_TYPES:
            raise HTTPException(status_code=415, detail="Unsupported file type.")
        head = await file.read(2048)
        if suffix == ".pdf" and not head.startswith(b"%PDF"):
            raise HTTPException(status_code=415, detail="Invalid PDF file.")
        if suffix in (".html", ".htm") and not any(tag in head.lower() for tag in (b"<html", b"<body")):
            raise HTTPException(status_code=415, detail="Invalid HTML file.")
        if suffix == ".txt":
            try:
                codecs.getincrementaldecoder("utf-8-sig")().decode(head, final=False)
            except UnicodeDecodeError:
                try:
                    head.decode("cp1252")
                except UnicodeDecodeError as error:
                    raise HTTPException(status_code=415, detail="Text file could not be decoded.") from error

        article_id = str(uuid4())
        upload_directory.mkdir(parents=True, exist_ok=True)
        destination = upload_directory / f"{article_id}{suffix}"
        created = False
        try:
            with destination.open("xb") as output:
                created = True
                size = len(head)
                output.write(head)
                while chunk := await file.read(64 * 1024):
                    size += len(chunk)
                    if size > MAX_UPLOAD_SIZE:
                        raise HTTPException(status_code=413, detail="File exceeds 10 MB.")
                    output.write(chunk)
            if suffix in (".docx", ".xlsx"):
                try:
                    await asyncio.to_thread(extract_document, destination, MEDIA_TYPES[suffix])
                except DocumentExtractionError as error:
                    raise HTTPException(status_code=415, detail=str(error)) from error
                except MissingParserError as error:
                    raise HTTPException(status_code=503, detail=str(error)) from error
            title = " ".join(filename.split())[:200] or "Untitled document"
            with write_transaction(database_path) as connection:
                connection.execute(
                    "INSERT INTO articles (id, title, media_type, file_path, upload_owned) VALUES (?, ?, ?, ?, 1)",
                    (article_id, title, MEDIA_TYPES[suffix], str(destination)),
                )
        except BaseException:
            if created:
                destination.unlink(missing_ok=True)
            raise
        finally:
            await file.close()
        return {"id": article_id, "status": "pending"}

    return app


app = create_app(enable_enrichment=True)