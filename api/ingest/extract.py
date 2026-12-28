from dataclasses import dataclass
from pathlib import Path
from struct import unpack_from
from zlib import error as ZlibError
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile, is_zipfile
from xml.sax import SAXException


DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_OOXML_EXPANDED_SIZE = 64 * 1024 * 1024
MAX_OOXML_ENTRIES = 2048
MAX_EXTRACTED_TEXT = 8 * 1024 * 1024
MAX_SPREADSHEET_ROWS = 100_000
MAX_SPREADSHEET_COLUMNS = 256
MAX_SPREADSHEET_CELLS = 500_000


@dataclass(frozen=True)
class ExtractedDocument:
    text: str
    title: str | None = None
    author: str | None = None
    published_at: str | None = None
    publisher: str | None = None


class DocumentExtractionError(ValueError):
    pass


class MissingParserError(RuntimeError):
    pass


def _first_line(text: str) -> str | None:
    return next((line.strip() for line in text.splitlines() if line.strip()), None)


def _extract_text(path: Path) -> ExtractedDocument:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("cp1252")
        except UnicodeDecodeError as error:
            raise DocumentExtractionError("Text file could not be decoded") from error
    first_line = _first_line(text)
    title = first_line if first_line and len(first_line) <= 120 else path.name
    return ExtractedDocument(text=text, title=title)


def _extract_pdf(path: Path) -> ExtractedDocument:
    try:
        from pypdf import PdfReader
    except ImportError as error:
        raise MissingParserError("PDF extraction requires the pypdf package") from error
    with path.open("rb") as source:
        reader = PdfReader(source)
        text = "\n\n".join(page.extract_text() or "" for page in reader.pages)
        metadata = reader.metadata
        title = metadata.title if metadata else None
        author = metadata.author if metadata else None
    return ExtractedDocument(text=text, title=title or _first_line(text), author=author)


def _extract_html(path: Path) -> ExtractedDocument:
    try:
        import trafilatura
    except ImportError as error:
        raise MissingParserError("HTML extraction requires the trafilatura package") from error
    raw = path.read_bytes()
    text = trafilatura.extract(
        raw, output_format="txt", include_comments=False, include_tables=True, favor_precision=True,
    ) or ""
    metadata = trafilatura.extract_metadata(raw)
    return ExtractedDocument(
        text=text,
        title=getattr(metadata, "title", None),
        author=getattr(metadata, "author", None),
        published_at=getattr(metadata, "date", None),
        publisher=getattr(metadata, "sitename", None),
    )


def _validate_ooxml(path: Path, media_type: str) -> None:
    if not is_zipfile(path):
        raise DocumentExtractionError("Invalid OOXML package")
    try:
        from defusedxml import ElementTree
        from defusedxml.common import DefusedXmlException
        from defusedxml.expatreader import DefusedExpatParser
    except ImportError as error:
        raise MissingParserError("OOXML extraction requires the defusedxml package") from error
    expected = {
        DOCX_MEDIA_TYPE: ("/word/document.xml", "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"),
        XLSX_MEDIA_TYPE: ("/xl/workbook.xml", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"),
    }
    try:
        with ZipFile(path) as archive:
            entries = archive.infolist()
            if not entries or len(entries) > MAX_OOXML_ENTRIES:
                raise DocumentExtractionError("Invalid OOXML archive entry count")
            names = set()
            expanded = 0
            for entry in entries:
                parts = entry.filename.split('/')
                if (entry.filename in names or entry.filename.startswith('/') or '\\' in entry.filename
                        or any(part in ('.', '..') for part in parts) or entry.flag_bits & 1
                        or entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED)):
                    raise DocumentExtractionError("Invalid or encrypted OOXML archive entry")
                archive.fp.seek(entry.header_offset)
                header = archive.fp.read(30)
                if (len(header) != 30 or header[:4] != b'PK\x03\x04'
                        or unpack_from('<H', header, 6)[0] != entry.flag_bits
                        or unpack_from('<H', header, 8)[0] != entry.compress_type):
                    raise DocumentExtractionError("Invalid or encrypted OOXML local header")
                names.add(entry.filename)
                expanded += entry.file_size
                if expanded > MAX_OOXML_EXPANDED_SIZE:
                    raise DocumentExtractionError("OOXML expanded size exceeds limit")
            if '[Content_Types].xml' not in names or '_rels/.rels' not in names:
                raise DocumentExtractionError("Invalid OOXML package")
            total = 0
            for entry in entries:
                with archive.open(entry) as source:
                    while chunk := source.read(64 * 1024):
                        total += len(chunk)
                        if total > MAX_OOXML_EXPANDED_SIZE:
                            raise DocumentExtractionError("OOXML expanded size exceeds limit")
                if entry.filename.endswith(('.xml', '.rels')):
                    with archive.open(entry) as source:
                        DefusedExpatParser(forbid_dtd=True, forbid_entities=True, forbid_external=True).parse(source)
            content_types = ElementTree.fromstring(archive.read('[Content_Types].xml'))
            part_name, expected_type = expected[media_type]
            if content_types.tag != '{http://schemas.openxmlformats.org/package/2006/content-types}Types':
                raise DocumentExtractionError("Invalid OOXML content types")
            overrides = [(item.get('PartName'), item.get('ContentType')) for item in content_types]
            if (part_name.lstrip('/') not in names or overrides.count((part_name, expected_type)) != 1
                    or sum(name == part_name for name, _ in overrides) != 1):
                raise DocumentExtractionError("OOXML package does not match the file type")
            relationships = ElementTree.fromstring(archive.read('_rels/.rels'))
            office_relations = [item for item in relationships if item.get('Type') ==
                                'http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument']
            if (relationships.tag != '{http://schemas.openxmlformats.org/package/2006/relationships}Relationships'
                    or len(office_relations) != 1 or office_relations[0].get('Target', '').lstrip('/') != part_name.lstrip('/')
                    or office_relations[0].get('TargetMode', '').lower() == 'external'):
                raise DocumentExtractionError("Invalid OOXML document relationship")
    except DocumentExtractionError:
        raise
    except (BadZipFile, OSError, EOFError, ValueError, RuntimeError, NotImplementedError, ElementTree.ParseError, ZlibError,
            SAXException, DefusedXmlException) as error:
        raise DocumentExtractionError("Invalid or encrypted OOXML package") from error


def _extract_docx(path: Path) -> ExtractedDocument:
    _validate_ooxml(path, DOCX_MEDIA_TYPE)
    try:
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError as error:
        raise MissingParserError("DOCX extraction requires the python-docx package") from error
    try:
        document = Document(path)
        lines = []
        size = 0
        def append(value: str) -> None:
            nonlocal size
            size += len(value) + 1
            if size > MAX_EXTRACTED_TEXT:
                raise DocumentExtractionError("Extracted OOXML text exceeds limit")
            lines.append(value)
        for block in document.iter_inner_content():
            if isinstance(block, Paragraph):
                append(block.text)
            elif isinstance(block, Table):
                for row in block.rows:
                    values = []
                    row_size = 0
                    for cell in row.cells:
                        value = cell.text.replace('\n', ' ')
                        row_size += len(value) + 1
                        if size + row_size > MAX_EXTRACTED_TEXT:
                            raise DocumentExtractionError("Extracted OOXML text exceeds limit")
                        values.append(value)
                    append('\t'.join(values))
        text = '\n'.join(lines)
        return ExtractedDocument(text=text, title=document.core_properties.title or _first_line(text), author=document.core_properties.author or None)
    except DocumentExtractionError:
        raise
    except Exception as error:
        raise DocumentExtractionError("Invalid DOCX document") from error


def _extract_xlsx(path: Path) -> ExtractedDocument:
    _validate_ooxml(path, XLSX_MEDIA_TYPE)
    try:
        from openpyxl import load_workbook
    except ImportError as error:
        raise MissingParserError("XLSX extraction requires the openpyxl package") from error
    try:
        workbook = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        try:
            lines = []
            size = 0
            cells = 0
            for sheet in workbook.worksheets:
                if sheet.sheet_state != 'visible':
                    continue
                if (sheet.max_row or 0) > MAX_SPREADSHEET_ROWS or (sheet.max_column or 0) > MAX_SPREADSHEET_COLUMNS:
                    raise DocumentExtractionError("Spreadsheet dimensions exceed limit")
                lines.append(f"[Sheet: {sheet.title}]")
                size += len(lines[-1]) + 1
                for row in sheet.iter_rows(values_only=True):
                    cells += len(row)
                    if cells > MAX_SPREADSHEET_CELLS:
                        raise DocumentExtractionError("Spreadsheet cell count exceeds limit")
                    values = []
                    row_size = 0
                    for value in row:
                        value = '' if value is None else str(value).replace('\n', ' ')
                        row_size += len(value) + 1
                        if size + row_size > MAX_EXTRACTED_TEXT:
                            raise DocumentExtractionError("Extracted OOXML text exceeds limit")
                        values.append(value)
                    line = '\t'.join(values).rstrip('\t')
                    size += len(line) + 1
                    if size > MAX_EXTRACTED_TEXT:
                        raise DocumentExtractionError("Extracted OOXML text exceeds limit")
                    lines.append(line)
            text = '\n'.join(lines)
            return ExtractedDocument(text=text, title=workbook.properties.title or path.name, author=workbook.properties.creator or None)
        finally:
            workbook.close()
    except DocumentExtractionError:
        raise
    except Exception as error:
        raise DocumentExtractionError("Invalid XLSX workbook") from error


def extract_document(path: Path, media_type: str) -> ExtractedDocument:
    path = Path(path)
    if media_type == "text/plain":
        return _extract_text(path)
    if media_type == "application/pdf":
        return _extract_pdf(path)
    if media_type == "text/html":
        return _extract_html(path)
    if media_type == DOCX_MEDIA_TYPE:
        return _extract_docx(path)
    if media_type == XLSX_MEDIA_TYPE:
        return _extract_xlsx(path)
    raise DocumentExtractionError(f"Unsupported media type: {media_type}")