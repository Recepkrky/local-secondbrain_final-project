from pathlib import Path

from . import ocr
from .base import Document, ParseError, Section


def parse(path: Path) -> Document:
    from PIL import Image, ImageOps

    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
    with image:
        if min(image.size) < 32:
            raise ParseError("Image is too small for OCR")
        image.thumbnail((4000, 4000))
        text: str = "\n".join(ocr.read_lines(image))
    return Document(path, "image", [Section(text)] if text else [],
                    warnings=[] if text else ["No text found by OCR"])
