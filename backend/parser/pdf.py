from pathlib import Path

from . import ocr
from .base import Document, ParseError, Section


def parse(path: Path) -> Document:
    import pymupdf
    from PIL import Image

    with path.open("rb") as stream:
        if b"%PDF-" not in stream.read(1024):
            raise ParseError("Not a PDF file (missing PDF header)")

    sections: list[Section] = []
    warnings: list[str] = []
    with pymupdf.open(path) as pdf:
        if pdf.needs_pass:
            raise ParseError("Encrypted PDF requires a password")
        title: str | None = (pdf.metadata or {}).get("title") or None
        for page in pdf:
            text: str = page.get_text(sort=True).strip()
            if len(text) < 20 and page.get_images():
                pixmap = page.get_pixmap(dpi=200, colorspace=pymupdf.csRGB, alpha=False)
                with Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples) as image:
                    recognized: str = "\n".join(ocr.read_lines(image))
                if recognized:
                    text = recognized
            if text:
                sections.append(Section(text, page=page.number + 1))
            else:
                warnings.append(f"Page {page.number + 1} has no readable text")
    return Document(path, "pdf", sections, title=title, warnings=warnings)

