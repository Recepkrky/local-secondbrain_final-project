import zipfile
from pathlib import Path

from .base import Document, ParseError, SectionBuilder


def parse(path: Path) -> Document:
    import docx
    from docx.table import Table

    if not zipfile.is_zipfile(path):
        raise ParseError("Not a DOCX file; legacy .doc is unsupported")
    with zipfile.ZipFile(path) as archive:
        if "word/document.xml" not in archive.namelist():
            raise ParseError("Missing Word document content")

    document = docx.Document(str(path))
    builder: SectionBuilder = SectionBuilder(separator="\n\n")
    for block in document.iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                cells: list[str] = []
                previous = None
                for cell in row.cells:
                    if cell._tc is not previous:
                        cells.append(cell.text.strip())
                    previous = cell._tc
                if any(cells):
                    builder.add(" | ".join(cells))
            continue
        text: str = block.text.strip()
        if not text:
            continue
        style: str = block.style.name if block.style is not None else ""
        if style.startswith("Heading") or style == "Title":
            builder.heading(text)
        else:
            builder.add(text)
    return Document(path, "docx", builder.finish(), title=document.core_properties.title or None)
