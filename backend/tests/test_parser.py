import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import docx
import pymupdf
from PIL import Image

from backend.parser import ParseError, parse_document
from backend.parser.text import decode


class ParserTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root: Path = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_text_bom_encodings_and_binary_rejection(self) -> None:
        for encoding in ("utf-8-sig", "utf-16", "utf-32"):
            self.assertEqual(decode("İstanbul café".encode(encoding)), "İstanbul café")
        self.assertEqual(decode(b"caf\xe9"), "café")
        with self.assertRaises(ParseError):
            decode(b"binary\x00payload")

    def test_markdown_headings_and_matching_fences(self) -> None:
        path: Path = self.root / "notes.md"
        path.write_text("# Title\nIntro\n## Install\n````python\n# not a heading\n```\n# still code\n````\nSteps\n## Empty heading\n")
        document = parse_document(path)
        self.assertEqual(document.title, "Title")
        self.assertEqual([section.heading for section in document.sections], ["Title", "Install", "Empty heading"])
        self.assertIn("# still code", document.sections[1].text)
        self.assertIn("````python", document.sections[1].text)
        self.assertEqual(document.sections[2].text, "Empty heading")

    def test_docx_headings_tables_and_equal_cells_are_preserved(self) -> None:
        path: Path = self.root / "notes.docx"
        document = docx.Document()
        document.add_heading("Install", level=1)
        document.add_paragraph("First step")
        table = document.add_table(rows=1, cols=2)
        for cell in table.rows[0].cells:
            cell.text = "same"
        document.add_heading("Run", level=1)
        document.add_paragraph("Second step")
        document.save(path)
        result = parse_document(path)
        self.assertEqual([section.heading for section in result.sections], ["Install", "Run"])
        self.assertIn("same | same", result.sections[0].text)
        self.assertIn("Second step", result.sections[1].text)

    def test_pdf_page_numbers_short_pages_and_empty_page_warning(self) -> None:
        path: Path = self.root / "paper.pdf"
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((40, 60), "Hi")
            pdf.new_page().insert_text((40, 60), "Docker containers package dependencies.")
            pdf.new_page()
            pdf.save(path)
        result = parse_document(path)
        self.assertEqual([section.page for section in result.sections], [1, 2])
        self.assertEqual(result.sections[0].text, "Hi")
        self.assertIn("Page 3", result.warnings[0])

    def test_scanned_pdf_ocr_keeps_page_location(self) -> None:
        image_path: Path = self.root / "scan.png"
        Image.new("RGB", (300, 150), "white").save(image_path)
        path: Path = self.root / "scan.pdf"
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_image(page.rect, filename=str(image_path))
            pdf.save(path)
        with patch("backend.parser.ocr.read_lines", return_value=["Scanned document text"]):
            result = parse_document(path)
        self.assertEqual(result.sections[0].text, "Scanned document text")
        self.assertEqual(result.sections[0].page, 1)

    def test_image_ocr_and_tiny_image_rejection(self) -> None:
        path: Path = self.root / "scan.png"
        Image.new("RGB", (300, 150), "white").save(path)
        with patch("backend.parser.ocr.read_lines", return_value=["Image text"]):
            result = parse_document(path)
        self.assertEqual(result.sections[0].text, "Image text")
        Image.new("RGB", (10, 10), "white").save(path)
        with self.assertRaises(ParseError):
            parse_document(path)

    def test_bad_pdf_docx_and_password_protected_pdf(self) -> None:
        for name in ("bad.pdf", "bad.docx"):
            path: Path = self.root / name
            path.write_text("Not a real document")
            with self.assertRaises(ParseError):
                parse_document(path)
        path = self.root / "secret.pdf"
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((40, 60), "Secret")
            pdf.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="secret")
        with self.assertRaises(ParseError):
            parse_document(path)


if __name__ == "__main__":
    unittest.main()
