from dataclasses import dataclass, field
from pathlib import Path


class ParseError(Exception):
    pass


@dataclass
class Section:
    text: str
    page: int | None = None
    heading: str | None = None


@dataclass
class Document:
    path: Path
    file_type: str
    sections: list[Section]
    title: str | None = None
    warnings: list[str] = field(default_factory=list)


class SectionBuilder:
    def __init__(self, separator: str = "\n") -> None:
        self.separator: str = separator
        self.sections: list[Section] = []
        self._heading: str | None = None
        self._parts: list[str] = []

    def heading(self, text: str) -> None:
        self._flush()
        self._heading = text

    def add(self, text: str) -> None:
        self._parts.append(text)

    def finish(self) -> list[Section]:
        self._flush()
        return self.sections

    def _flush(self) -> None:
        body: str = self.separator.join(self._parts).strip()
        text: str = self.separator.join(part for part in (self._heading, body) if part)
        if text:
            self.sections.append(Section(text, heading=self._heading))
        self._parts = []
        self._heading = None
