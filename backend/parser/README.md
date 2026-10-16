# Document parsers

Adapted from Recep's `backend/parsers` on branch `recep`, using package imports
under `backend.parser` and the existing Hakan indexing pipeline.

```python
from pathlib import Path
from backend.parser import parse_document

document = parse_document(Path("report.pdf"))
for section in document.sections:
    print(section.page, section.heading, section.text)
```

- PDF: PyMuPDF page text; short image-based pages use RapidOCR. Short valid text
  pages are retained instead of being dropped at the old 20-character threshold.
- DOCX: paragraphs/tables in source order, headings retained. Equal neighbouring
  cells are kept; duplicate merged cells are skipped by XML identity.
- Images: EXIF correction, RGB conversion, size limit, then OCR.
- TXT/Markdown: lightweight text readers; Markdown ATX headings (`#`, `##`, etc.)
  create sections and fenced code is kept intact. UTF BOMs and Windows-1252 text
  are supported. The pipeline calls these readers directly.

`Document` contains ordered `Section` objects with optional page/heading metadata.
No document/chunk text is written to SQLite. The parser's output is temporary RAM
used during indexing or retrieval. OCR loads lazily and is released after parsing.

Unsupported, corrupt or encrypted documents raise `ParseError`; missing files
remain filesystem errors so the watcher can handle concurrent deletion correctly.
