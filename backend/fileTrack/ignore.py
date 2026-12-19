"""Gitignore-style exclusion rules for the watched directory tree.

Reads optional `.gitignore` and `.coreignore` files from the watched root down to
each candidate path's parent directory (never walking above the watched root, so a
parent repository's own `.gitignore` cannot hide the watched folder).

Precedence (lowest to highest, matching `gitignore(5)`):
1. Shallow ancestor directories before deeper ones.
2. Within the same directory, `.gitignore` before `.coreignore` (so `.coreignore`
   can exclude heavy directories like `assets/` without changing Git, or re-include
   a Git-ignored path with `!`).
3. Earlier lines before later lines within the same file.

As in `gitignore(5)`, once an ancestor directory is ignored, a file inside it cannot
be re-included by a negation pattern (use `dir/*` with `!dir/keep.md` instead).
Default exclusions (hidden entries, `.git`, `.venv`, `__pycache__`, `node_modules`,
temporary files, and unsupported suffixes) are applied separately in `pipeline.py`
and cannot be bypassed by negation rules.
"""

import re
import sys
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

COREIGNORE_NAME: str = ".coreignore"
GITIGNORE_NAME: str = ".gitignore"
IGNORE_FILES: tuple[str, ...] = (GITIGNORE_NAME, COREIGNORE_NAME)
DEFAULT_CASE_SENSITIVE: bool = sys.platform not in ("darwin", "win32")


@dataclass(frozen=True)
class IgnoreRule:
    regex: re.Pattern[str]
    negated: bool
    dir_only: bool


def _strip_unescaped_trailing_spaces(line: str) -> str:
    end: int = len(line)
    while end > 0 and line[end - 1] == " ":
        # Count consecutive backslashes before the space; an odd count escapes it.
        slashes: int = 0
        cursor: int = end - 2
        while cursor >= 0 and line[cursor] == "\\":
            slashes += 1
            cursor -= 1
        if slashes % 2 == 1:
            break
        end -= 1
    return line[:end]


POSIX_CLASSES = {
    "alnum": "a-zA-Z0-9", "alpha": "a-zA-Z", "blank": r" \t", "cntrl": r"\x00-\x1f\x7f",
    "digit": "0-9", "graph": r"\x21-\x7e", "lower": "a-z", "print": r"\x20-\x7e",
    "punct": r"\x21-\x2f\x3a-\x40\x5b-\x60\x7b-\x7e", "space": r" \t-\r",
    "upper": "A-Z", "xdigit": "0-9a-fA-F",
}
NAMED_CLASS = re.compile(r"\[:([a-z]+):\]")


def _segment_to_regex(segment: str) -> str:
    """Translate a single `/`-free gitignore glob segment to a regex fragment."""
    out: list[str] = []
    index: int = 0
    length: int = len(segment)
    while index < length:
        char: str = segment[index]
        if char == "\\":
            if index + 1 < length:
                out.append(re.escape(segment[index + 1]))
                index += 2
            else:
                out.append(re.escape("\\"))
                index += 1
        elif char == "*":
            out.append("[^/]*")
            while index < length and segment[index] == "*":
                index += 1
        elif char == "?":
            out.append("[^/]")
            index += 1
        elif char == "[":
            close: int = index + 1
            if close < length and segment[close] in ("!", "^"):
                close += 1
            if close < length and segment[close] == "]":
                close += 1
            while close < length and segment[close] != "]":
                if named := NAMED_CLASS.match(segment, close):
                    close = named.end()
                    continue
                if segment[close] == "\\" and close + 1 < length:
                    close += 2
                else:
                    close += 1
            if close >= length:
                out.append(re.escape("["))
                index += 1
            else:
                raw_body: str = segment[index + 1 : close]
                body_parts: list[str] = []
                pos: int = 0
                if raw_body.startswith(("!", "^")):
                    body_parts.append("^")
                    pos = 1
                while pos < len(raw_body):
                    if named := NAMED_CLASS.match(raw_body, pos):
                        if named[1] not in POSIX_CLASSES:
                            return "(?!)"
                        body_parts.append(POSIX_CLASSES[named[1]])
                        pos = named.end()
                        continue
                    ch: str = raw_body[pos]
                    if ch == "\\" and pos + 1 < len(raw_body):
                        body_parts.append(re.escape(raw_body[pos + 1]))
                        pos += 2
                    elif ch in ("[", "]", "\\"):
                        body_parts.append("\\" + ch)
                        pos += 1
                    else:
                        body_parts.append(ch)
                        pos += 1
                # Never match a directory separator inside a character class.
                out.append(f"(?=[^/])[{''.join(body_parts)}]")
                index = close + 1
        else:
            out.append(re.escape(char))
            index += 1
    return "".join(out)


def _pattern_to_regex(pattern: str, anchored: bool, case_sensitive: bool) -> re.Pattern[str]:
    segments: list[str] = []
    for segment in pattern.split("/"):
        if segment == "**" and segments and segments[-1] == "**":
            continue
        segments.append(segment)

    if segments == ["**"]:
        body = ".+"
    else:
        parts: list[str] = []
        last: int = len(segments) - 1
        for index, segment in enumerate(segments):
            if segment == "**":
                if index == 0:
                    parts.append("(?:.+/)?")
                elif index == last:
                    parts.append("/.+")
                else:
                    parts.append("/(?:.+/)?")
            else:
                prefix: str = "/" if index > 0 and segments[index - 1] != "**" else ""
                parts.append(prefix + _segment_to_regex(segment))
        body = "".join(parts)

    flags: int = 0 if case_sensitive else re.IGNORECASE
    if anchored:
        return re.compile(f"^{body}$", flags)
    return re.compile(f"(?:^|/){body}$", flags)


def parse_ignore_lines(text: str, case_sensitive: bool = DEFAULT_CASE_SENSITIVE) -> tuple[IgnoreRule, ...]:
    """Parse gitignore-formatted text into compiled rules."""
    rules: list[IgnoreRule] = []
    for raw_line in text.splitlines():
        if not raw_line or raw_line.startswith("#"):
            continue
        line: str = _strip_unescaped_trailing_spaces(raw_line)
        if not line:
            continue
        negated: bool = False
        if line.startswith("!"):
            negated = True
            line = line[1:]
        dir_only: bool = line.endswith("/")
        if dir_only:
            line = line[:-1]
        if not line:
            continue
        anchored: bool = "/" in line
        if line.startswith("/"):
            line = line[1:]
        if not line:
            continue
        try:
            regex: re.Pattern[str] = _pattern_to_regex(line, anchored, case_sensitive)
        except re.error:
            continue
        rules.append(IgnoreRule(regex=regex, negated=negated, dir_only=dir_only))
    return tuple(rules)


class IgnoreMatcher:
    """Evaluates `.gitignore` and `.coreignore` rules under one resolved watch root."""

    def __init__(self, root: Path, case_sensitive: bool = DEFAULT_CASE_SENSITIVE) -> None:
        self.root: Path = root.resolve()
        self.case_sensitive: bool = case_sensitive
        self._lock: Lock = Lock()
        self._cache: dict[Path, tuple[tuple[int, int] | None, tuple[IgnoreRule, ...]]] = {}


    def clear(self) -> None:
        with self._lock:
            self._cache.clear()


    def _rules_for_file(self, ignore_file: Path) -> tuple[IgnoreRule, ...]:
        try:
            if ignore_file.is_symlink():
                return ()
            stat = ignore_file.stat()
            stamp: tuple[int, int] | None = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            with self._lock:
                self._cache.pop(ignore_file, None)
            return ()

        with self._lock:
            cached = self._cache.get(ignore_file)
            if cached is not None and cached[0] == stamp:
                return cached[1]

        try:
            if not ignore_file.is_file():
                rules: tuple[IgnoreRule, ...] = ()
            else:
                text: str = ignore_file.read_text(encoding="utf-8", errors="replace")
                rules = parse_ignore_lines(text, self.case_sensitive)
        except OSError:
            rules = ()

        with self._lock:
            self._cache[ignore_file] = (stamp, rules)
        return rules


    def _matches_entry(self, entry: Path, is_dir: bool) -> bool:
        ignored: bool = False
        relative_parent_parts: tuple[str, ...] = entry.parent.relative_to(self.root).parts
        base: Path = self.root
        for depth in range(len(relative_parent_parts) + 1):
            if depth > 0:
                base = base / relative_parent_parts[depth - 1]
            rel: str = entry.relative_to(base).as_posix()
            for filename in IGNORE_FILES:
                for rule in self._rules_for_file(base / filename):
                    if rule.dir_only and not is_dir:
                        continue
                    if rule.regex.search(rel) is not None:
                        ignored = not rule.negated
        return ignored


    def is_ignored(self, path: Path, *, is_dir: bool = False) -> bool:
        resolved: Path = path.resolve()
        if resolved == self.root or not resolved.is_relative_to(self.root):
            return False

        parts: tuple[str, ...] = resolved.relative_to(self.root).parts
        current: Path = self.root
        for index, part in enumerate(parts):
            current = current / part
            current_is_dir: bool = True if index < len(parts) - 1 else is_dir
            if self._matches_entry(current, current_is_dir):
                return True
        return False
