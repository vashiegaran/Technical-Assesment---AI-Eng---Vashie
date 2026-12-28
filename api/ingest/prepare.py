from dataclasses import dataclass
from pathlib import Path

from api.ingest.clean import clean_text
from api.ingest.extract import ExtractedDocument, extract_document
from api.ingest.quality import validate_and_hash


@dataclass(frozen=True)
class PreparedDocument:
    metadata: ExtractedDocument
    clean_text: str
    content_hash: str


def prepare_document(path: Path, media_type: str) -> PreparedDocument:
    extracted = extract_document(path, media_type)
    text = clean_text(extracted.text, is_pdf=media_type == "application/pdf")
    return PreparedDocument(metadata=extracted, clean_text=text, content_hash=validate_and_hash(text))