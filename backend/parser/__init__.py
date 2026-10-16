from pathlib import Path

from .base import Document, ParseError, Section
from .text import parse_markdown, parse_text

SUPPORTED_SUFFIXES: frozenset[str] = frozenset({".txt", ".md", ".pdf", ".docx", ".png", ".jpg", ".jpeg", ".webp"})


def parse_document(path: Path) -> Document:
    try:
        suffix: str = path.suffix.lower()
        if suffix == ".txt":
            return parse_text(path)
        if suffix == ".md":
            return parse_markdown(path)
        if suffix == ".pdf":
            from .pdf import parse
        elif suffix == ".docx":
            from .docx import parse
        elif suffix in {".png", ".jpg", ".jpeg", ".webp"}:
            from .image import parse
        else:
            raise ParseError(f"Unsupported file format: {suffix}")
        return parse(path)
    except (FileNotFoundError, PermissionError, ParseError):
        raise
    except Exception as error:
        raise ParseError(f"{path.name}: {error}") from error
    finally:
        # OCR is temporary; searching text documents never loads its model.
        from .ocr import release
        release()


__all__ = ["Document", "ParseError", "Section", "SUPPORTED_SUFFIXES", "parse_document"]
