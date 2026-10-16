import codecs
import re
from pathlib import Path

from .base import Document, ParseError, Section, SectionBuilder

HEADING: re.Pattern[str] = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE: re.Pattern[str] = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def decode(raw: bytes) -> str:
    for bom, encoding in ((codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
                          (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
        if raw.startswith(bom):
            return raw.decode(encoding)
    if b"\x00" in raw:
        raise ParseError("Binary data is not a text document")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def parse_text(path: Path) -> Document:
    text: str = decode(path.read_bytes()).strip()
    return Document(path, "txt", [Section(text)] if text else [])


def parse_markdown(path: Path) -> Document:
    builder: SectionBuilder = SectionBuilder()
    title: str | None = None
    fence_character: str | None = None
    fence_length: int = 0
    for line in decode(path.read_bytes()).splitlines():
        fence = FENCE.match(line)
        if fence:
            marker: str = fence.group(1)
            if fence_character is None:
                fence_character, fence_length = marker[0], len(marker)
            elif marker[0] == fence_character and len(marker) >= fence_length and not fence.group(2).strip():
                fence_character = None
            builder.add(line)
            continue
        heading = HEADING.match(line) if fence_character is None else None
        if heading:
            builder.heading(heading.group(2))
            if title is None and len(heading.group(1)) == 1:
                title = heading.group(2)
        else:
            builder.add(line)
    return Document(path, "md", builder.finish(), title=title)
