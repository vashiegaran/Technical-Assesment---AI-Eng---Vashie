from pathlib import Path
from types import SimpleNamespace
import importlib.util
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZIP_DEFLATED, ZipFile

from api.ingest.extract import DOCX_MEDIA_TYPE, XLSX_MEDIA_TYPE, DocumentExtractionError, MissingParserError, _validate_ooxml, extract_document
from api.ingest.prepare import prepare_document
from api.ingest.quality import DocumentQualityError


class DocumentExtractionTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def test_extracts_utf8_and_falls_back_to_windows_1252(self) -> None:
        path = self.folder / "article.txt"
        for encoding in ("utf-8", "cp1252"):
            with self.subTest(encoding=encoding):
                path.write_bytes("Caf\u00e9 in Penang\nLocal chip news.".encode(encoding))
                document = extract_document(path, "text/plain")
                self.assertEqual(document.title, "Caf\u00e9 in Penang")
                self.assertIn("Local chip news", document.text)

    def test_text_title_falls_back_to_filename(self) -> None:
        path = self.folder / "article.txt"
        path.write_text("x" * 121, encoding="utf-8")
        self.assertEqual(extract_document(path, "text/plain").title, "article.txt")

    def test_invalid_encoding_and_media_type_are_rejected(self) -> None:
        path = self.folder / "article.txt"
        path.write_bytes(b"\x81")
        with self.assertRaisesRegex(DocumentExtractionError, "decoded"):
            extract_document(path, "text/plain")
        with self.assertRaisesRegex(DocumentExtractionError, "Unsupported media type"):
            extract_document(path, "application/zip")

    def test_prepares_real_text_file_without_database_or_network(self) -> None:
        path = self.folder / "article.txt"
        path.write_text("Chip industry\n" + "chip supply chain news " * 20, encoding="utf-8")
        document = prepare_document(path, "text/plain")
        self.assertEqual(document.metadata.title, "Chip industry")
        self.assertEqual(len(document.content_hash), 64)
        self.assertIn("chip supply chain", document.clean_text)

    def test_empty_document_fails_quality_check(self) -> None:
        path = self.folder / "empty.txt"
        path.write_text("", encoding="utf-8")
        with self.assertRaisesRegex(DocumentQualityError, "No extractable text"):
            prepare_document(path, "text/plain")

    def test_pdf_adapter_extracts_pages_and_metadata(self) -> None:
        path = self.folder / "article.pdf"
        path.write_bytes(b"fixture")
        pages = [SimpleNamespace(extract_text=lambda: "First page"), SimpleNamespace(extract_text=lambda: "Second page")]
        reader = Mock(return_value=SimpleNamespace(pages=pages, metadata=SimpleNamespace(title="PDF title", author="Author")))
        with patch.dict("sys.modules", {"pypdf": SimpleNamespace(PdfReader=reader)}):
            document = extract_document(path, "application/pdf")
        self.assertEqual((document.text, document.title, document.author), ("First page\n\nSecond page", "PDF title", "Author"))

    def test_html_adapter_extracts_text_and_metadata(self) -> None:
        path = self.folder / "article.html"
        path.write_bytes(b"<html><body>Article</body></html>")
        extract = Mock(return_value="Article")
        metadata = SimpleNamespace(title="HTML title", author="Author", date="2025-01-01", sitename="News")
        parser = SimpleNamespace(extract=extract, extract_metadata=Mock(return_value=metadata))
        with patch.dict("sys.modules", {"trafilatura": parser}):
            document = extract_document(path, "text/html")
        self.assertEqual((document.text, document.title, document.published_at, document.publisher), ("Article", "HTML title", "2025-01-01", "News"))
        self.assertTrue(extract.call_args.kwargs["include_tables"])
        self.assertFalse(extract.call_args.kwargs["include_comments"])

    def test_missing_parser_dependencies_fail_clearly(self) -> None:
        path = self.folder / "article"
        for module, media_type in (("pypdf", "application/pdf"), ("trafilatura", "text/html")):
            with self.subTest(module=module), patch.dict("sys.modules", {module: None}):
                with self.assertRaisesRegex(MissingParserError, module):
                    extract_document(path, media_type)

    def test_pdf_without_metadata_uses_first_nonempty_line(self) -> None:
        path = self.folder / "article.pdf"
        path.write_bytes(b"fixture")
        reader = Mock(return_value=SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: "\nPDF heading\nText")], metadata=None))
        with patch.dict("sys.modules", {"pypdf": SimpleNamespace(PdfReader=reader)}):
            self.assertEqual(extract_document(path, "application/pdf").title, "PDF heading")

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "pypdf is not installed")
    def test_real_pdf_parser_handles_empty_page(self) -> None:
        from pypdf import PdfWriter

        path = self.folder / "blank.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        with path.open("wb") as destination:
            writer.write(destination)
        with self.assertRaisesRegex(DocumentQualityError, "No extractable text"):
            prepare_document(path, "application/pdf")

    @unittest.skipUnless(importlib.util.find_spec("trafilatura"), "trafilatura is not installed")
    def test_real_html_parser_extracts_article(self) -> None:
        path = self.folder / "article.html"
        body = "Malaysia has a growing semiconductor industry with companies investing in advanced manufacturing. " * 15
        path.write_text(f"<html><head><title>Semiconductor news</title></head><body><article><h1>Semiconductor news</h1><p>{body}</p></article></body></html>", encoding="utf-8")
        document = prepare_document(path, "text/html")
        self.assertIn("semiconductor industry", document.clean_text)
        self.assertEqual(len(document.content_hash), 64)


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('docx', 'openpyxl', 'defusedxml')), 'Office parsers are not installed')
class OfficeExtractionTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        guard = patch('socket.getaddrinfo', side_effect=AssertionError('Unexpected DNS access'))
        guard.start()
        self.addCleanup(guard.stop)

    def create_docx(self) -> Path:
        from docx import Document
        document = Document()
        document.add_paragraph('Before table')
        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).text = 'First cell'
        table.cell(0, 1).text = 'Second cell'
        document.add_paragraph('After table')
        path = self.folder / 'fixture.docx'
        document.save(path)
        return path

    def create_xlsx(self) -> Path:
        from openpyxl import Workbook
        workbook = Workbook()
        workbook.active.title = 'Results'
        workbook.active.append(['Name', 'Total'])
        workbook.active.append(['Chip', '=1+2'])
        hidden = workbook.create_sheet('Secret')
        hidden.append(['hidden value'])
        hidden.sheet_state = 'hidden'
        workbook.create_sheet('Next').append(['More data'])
        path = self.folder / 'fixture.xlsx'
        workbook.save(path)
        workbook.close()
        return path

    def test_docx_preserves_paragraph_and_table_order(self) -> None:
        document = extract_document(self.create_docx(), DOCX_MEDIA_TYPE)
        self.assertEqual(document.text, 'Before table\nFirst cell\tSecond cell\nAfter table')

    def test_xlsx_visible_sheets_and_formulas(self) -> None:
        document = extract_document(self.create_xlsx(), XLSX_MEDIA_TYPE)
        self.assertEqual(document.text, '[Sheet: Results]\nName\tTotal\nChip\t=1+2\n[Sheet: Next]\nMore data')
        self.assertNotIn('hidden value', document.text)

    def test_rejects_mismatched_malformed_and_oversized_archives(self) -> None:
        docx = self.create_docx()
        xlsx = self.create_xlsx()
        for path, media_type in ((docx, XLSX_MEDIA_TYPE), (xlsx, DOCX_MEDIA_TYPE)):
            with self.subTest(path=path), self.assertRaises(DocumentExtractionError):
                extract_document(path, media_type)
        broken = self.folder / 'broken.docx'
        broken.write_bytes(docx.read_bytes()[:80])
        with self.assertRaises(DocumentExtractionError):
            extract_document(broken, DOCX_MEDIA_TYPE)
        with patch('api.ingest.extract.MAX_OOXML_EXPANDED_SIZE', 1024):
            with self.assertRaisesRegex(DocumentExtractionError, 'expanded size'):
                extract_document(docx, DOCX_MEDIA_TYPE)
        with patch('api.ingest.extract.MAX_OOXML_ENTRIES', 1):
            with self.assertRaisesRegex(DocumentExtractionError, 'entry count'):
                extract_document(xlsx, XLSX_MEDIA_TYPE)

    def test_rejects_encrypted_entries_duplicate_names_and_unsafe_xml(self) -> None:
        path = self.create_docx()
        original = path.read_bytes()
        encrypted = bytearray(original)
        local = encrypted.find(b'PK\x03\x04')
        central = encrypted.find(b'PK\x01\x02')
        encrypted[local + 6] |= 1
        encrypted[central + 8] |= 1
        path.write_bytes(encrypted)
        with self.assertRaisesRegex(DocumentExtractionError, 'encrypted'):
            extract_document(path, DOCX_MEDIA_TYPE)
        for name, content in (('word/document.xml', b'<duplicate/>'), ('unsafe.xml', b'<!DOCTYPE x [<!ENTITY a "x">]><x>&a;</x>')):
            with self.subTest(name=name):
                path.write_bytes(original)
                with ZipFile(path, 'a', ZIP_DEFLATED) as archive:
                    with patch('warnings.warn'):
                        archive.writestr(name, content)
                with self.assertRaises(DocumentExtractionError):
                    extract_document(path, DOCX_MEDIA_TYPE)

    def test_output_limits_are_enforced(self) -> None:
        for path, media_type in ((self.create_docx(), DOCX_MEDIA_TYPE), (self.create_xlsx(), XLSX_MEDIA_TYPE)):
            with self.subTest(path=path), patch('api.ingest.extract.MAX_EXTRACTED_TEXT', 8):
                with self.assertRaisesRegex(DocumentExtractionError, 'text exceeds'):
                    extract_document(path, media_type)
        with patch('api.ingest.extract.MAX_SPREADSHEET_COLUMNS', 1):
            with self.assertRaisesRegex(DocumentExtractionError, 'dimensions'):
                extract_document(self.create_xlsx(), XLSX_MEDIA_TYPE)


@unittest.skipUnless(importlib.util.find_spec('defusedxml'), 'defusedxml is not installed')
class OfficePackageValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'fixture.docx'

    def make_archive(self, document_xml=b'<document/>', extra=()) -> None:
        types = (b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                 b'<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                 b'</Types>')
        relationships = (b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                         b'<Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                         b'</Relationships>')
        with ZipFile(self.path, 'w', ZIP_DEFLATED) as archive:
            archive.writestr('[Content_Types].xml', types)
            archive.writestr('_rels/.rels', relationships)
            archive.writestr('word/document.xml', document_xml)
            for name, value in extra:
                archive.writestr(name, value)

    def test_valid_package_and_mismatched_type(self) -> None:
        self.make_archive()
        _validate_ooxml(self.path, DOCX_MEDIA_TYPE)
        with self.assertRaisesRegex(DocumentExtractionError, 'match'):
            _validate_ooxml(self.path, XLSX_MEDIA_TYPE)

    def test_corrupt_deflate_stream_is_rejected(self) -> None:
        from zlib import error as ZlibError

        self.make_archive()
        with patch('zipfile.ZipFile.open', side_effect=ZlibError('invalid compressed data')):
            with self.assertRaisesRegex(DocumentExtractionError, 'Invalid or encrypted'):
                _validate_ooxml(self.path, DOCX_MEDIA_TYPE)

    def test_zip_bomb_and_entry_limit(self) -> None:
        self.make_archive(extra=(('payload.bin', b'x' * 100_000),))
        with patch('api.ingest.extract.MAX_OOXML_EXPANDED_SIZE', 4096):
            with self.assertRaisesRegex(DocumentExtractionError, 'expanded size'):
                _validate_ooxml(self.path, DOCX_MEDIA_TYPE)
        with patch('api.ingest.extract.MAX_OOXML_ENTRIES', 2):
            with self.assertRaisesRegex(DocumentExtractionError, 'entry count'):
                _validate_ooxml(self.path, DOCX_MEDIA_TYPE)

    def test_dtd_duplicate_traversal_and_encryption_rejected(self) -> None:
        self.make_archive(document_xml=b'<!DOCTYPE x [<!ENTITY a "x">]><x>&a;</x>')
        with self.assertRaises(DocumentExtractionError):
            _validate_ooxml(self.path, DOCX_MEDIA_TYPE)
        for name in ('word/document.xml', '../outside'):
            with self.subTest(name=name), patch('warnings.warn'):
                self.make_archive(extra=((name, b'data'),))
                with self.assertRaises(DocumentExtractionError):
                    _validate_ooxml(self.path, DOCX_MEDIA_TYPE)
        self.make_archive()
        data = bytearray(self.path.read_bytes())
        data[data.find(b'PK\x03\x04') + 6] |= 1
        self.path.write_bytes(data)
        with self.assertRaisesRegex(DocumentExtractionError, 'encrypted'):
            _validate_ooxml(self.path, DOCX_MEDIA_TYPE)
        data[data.find(b'PK\x01\x02') + 8] |= 1
        self.path.write_bytes(data)
        with self.assertRaisesRegex(DocumentExtractionError, 'encrypted'):
            _validate_ooxml(self.path, DOCX_MEDIA_TYPE)