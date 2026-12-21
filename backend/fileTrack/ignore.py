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
from typing import Any

COREIGNORE_NAME: str = ".coreignore"
GITIGNORE_NAME: str = ".gitignore"
IGNORE_FILES: tuple[str, ...] = (GITIGNORE_NAME, COREIGNORE_NAME)
DEFAULT_CASE_SENSITIVE: bool = sys.platform not in ("darwin", "win32")


@dataclass(frozen=True)
class IgnoreRule:
    regex: re.Pattern[str]
    negated: bool
    dir_only: bool
    raw: str = ""
    line_number: int = 0


@dataclass(frozen=True)
class IgnoreMatch:
    source_file: Path
    source_kind: str  # "coreignore" | "gitignore" | "git_exclude"
    pattern: str
    line_number: int
    matched_path: Path
    is_dir_match: bool


def to_ignore_pattern(rel_posix: str, *, is_dir: bool = False) -> str:
    """Format a root-relative POSIX path as an anchored exact `.coreignore` pattern."""
    escaped = re.sub(r"([\\*?\[])", r"\\\1", rel_posix)
    escaped = re.sub(r" +$", lambda match: match.group(0).replace(" ", r"\ "), escaped)
    suffix = "/" if is_dir and not escaped.endswith("/") else ""
    return f"/{escaped}{suffix}"


def _has_unescaped_glob(pattern: str) -> bool:
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "\\":
            index += 2
            continue
        if char in ("*", "?", "["):
            return True
        index += 1
    return False


def _unescape_pattern(pattern: str) -> str:
    out: list[str] = []
    index = 0
    while index < len(pattern):
        if pattern[index] == "\\" and index + 1 < len(pattern):
            out.append(pattern[index + 1])
            index += 2
        else:
            out.append(pattern[index])
            index += 1
    return "".join(out)


def is_exact_rule_for(
    raw_line: str,
    rel_posix: str,
    *,
    is_dir: bool,
    negated: bool = False,
    case_sensitive: bool = DEFAULT_CASE_SENSITIVE,
) -> bool:
    """True when `raw_line` targets `rel_posix` (relative to the ignore file's dir) without globs."""
    if not raw_line or raw_line.startswith("#"):
        return False
    line = _strip_unescaped_trailing_spaces(raw_line)
    if not line:
        return False
    line_negated = line.startswith("!")
    if line_negated != negated:
        return False
    if line_negated:
        line = line[1:]
    dir_only = line.endswith("/")
    if dir_only:
        if not is_dir:
            return False
        line = line[:-1]
    if not line or _has_unescaped_glob(line):
        return False
    anchored = "/" in line
    if line.startswith("/"):
        line = line[1:]
    if not line:
        return False
    literal = _unescape_pattern(line)
    if not anchored and "/" in rel_posix:
        # Unanchored single-segment rule like `assets/` could match other paths too;
        # only treat it as exact when `rel_posix` itself is directly in that directory.
        return False
    if case_sensitive:
        return literal == rel_posix
    return literal.casefold() == rel_posix.casefold()


def find_enclosing_git_root(directory: Path) -> Path | None:
    """Nearest ancestor directory (including `directory`) containing `.git`, if any."""
    resolved = directory.resolve()
    for candidate in (resolved, *resolved.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def parse_coreignore_entries(text: str) -> list[dict[str, Any]]:
    """Active non-comment rule lines in `.coreignore` with 1-based line numbers."""
    entries: list[dict[str, Any]] = []
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        if not raw_line or raw_line.startswith("#"):
            continue
        cleaned = _strip_unescaped_trailing_spaces(raw_line)
        if not cleaned:
            continue
        entries.append({
            "line": line_number,
            "pattern": cleaned,
            "negated": cleaned.startswith("!"),
        })
    return entries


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
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        if not raw_line or raw_line.startswith("#"):
            continue
        line: str = _strip_unescaped_trailing_spaces(raw_line)
        if not line:
            continue
        cleaned: str = line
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
        rules.append(IgnoreRule(
            regex=regex, negated=negated, dir_only=dir_only, raw=cleaned, line_number=line_number,
        ))
    return tuple(rules)


class IgnoreMatcher:
    """Evaluates `.gitignore` and `.coreignore` rules under one resolved watch root.

    When `root` is a tracked subfolder inside a Git repository, enclosing `.gitignore`
    files up to the repository root are also respected—unless those ancestor rules
    ignore `root` itself (e.g. a user explicitly watching a gitignored directory).
    """

    def __init__(self, root: Path, case_sensitive: bool = DEFAULT_CASE_SENSITIVE) -> None:
        self.root: Path = root.resolve()
        self.case_sensitive: bool = case_sensitive
        self.git_root: Path | None = find_enclosing_git_root(self.root)
        self._lock: Lock = Lock()
        self._cache: dict[Path, tuple[tuple[int, int] | None, tuple[IgnoreRule, ...]]] = {}


    def clear(self) -> None:
        self.git_root = find_enclosing_git_root(self.root)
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


    def _apply_file(
        self, ignore_file: Path, source_kind: str, base: Path, entry: Path, is_dir: bool,
        current_match: IgnoreMatch | None,
    ) -> IgnoreMatch | None:
        rel: str = entry.relative_to(base).as_posix()
        match = current_match
        for rule in self._rules_for_file(ignore_file):
            if rule.dir_only and not is_dir:
                continue
            if rule.regex.search(rel) is not None:
                if rule.negated:
                    match = None
                else:
                    match = IgnoreMatch(
                        source_file=ignore_file,
                        source_kind=source_kind,
                        pattern=rule.raw,
                        line_number=rule.line_number,
                        matched_path=entry,
                        is_dir_match=is_dir,
                    )
        return match


    def _git_exclude_file(self) -> Path | None:
        if self.git_root is None:
            return None
        exclude = self.git_root / ".git" / "info" / "exclude"
        return exclude if exclude.is_file() and not exclude.is_symlink() else None


    def _ancestor_git_dirs(self) -> tuple[Path, ...]:
        """Directories from `git_root` down to `self.root.parent`, if `self.root` is not gitignored."""
        if self.git_root is None or self.git_root == self.root:
            return ()
        if not self.root.is_relative_to(self.git_root):
            return ()
        rel_parts = self.root.relative_to(self.git_root).parts
        # Check whether ancestor gitignore rules exclude `self.root` (or an intermediate folder).
        exclude_file = self._git_exclude_file()
        ancestors: list[Path] = []
        current = self.git_root
        for part in rel_parts:
            ancestors.append(current)
            target = current / part
            match: IgnoreMatch | None = None
            if exclude_file is not None:
                match = self._apply_file(exclude_file, "git_exclude", self.git_root, target, True, match)
            for base in ancestors:
                match = self._apply_file(base / GITIGNORE_NAME, "gitignore", base, target, True, match)
            if match is not None:
                return ()
            current = target
        return tuple(ancestors)


    def inherited_gitignore(self) -> Path | None:
        """Nearest active `.gitignore` above `self.root` (inside enclosing Git repo), if any."""
        for base in reversed(self._ancestor_git_dirs()):
            candidate = base / GITIGNORE_NAME
            if candidate.is_file() and not candidate.is_symlink():
                return candidate
        return None


    def _match_entry(self, entry: Path, is_dir: bool, ancestor_git_dirs: tuple[Path, ...]) -> IgnoreMatch | None:
        match: IgnoreMatch | None = None
        if self.git_root is not None and (self.git_root == self.root or ancestor_git_dirs):
            exclude_file = self._git_exclude_file()
            if exclude_file is not None:
                match = self._apply_file(exclude_file, "git_exclude", self.git_root, entry, is_dir, match)
        for base in ancestor_git_dirs:
            match = self._apply_file(base / GITIGNORE_NAME, "gitignore", base, entry, is_dir, match)

        relative_parent_parts: tuple[str, ...] = entry.parent.relative_to(self.root).parts
        base = self.root
        for depth in range(len(relative_parent_parts) + 1):
            if depth > 0:
                base = base / relative_parent_parts[depth - 1]
            for filename, kind in ((GITIGNORE_NAME, "gitignore"), (COREIGNORE_NAME, "coreignore")):
                match = self._apply_file(base / filename, kind, base, entry, is_dir, match)
        return match


    def explain_ignored(self, path: Path, *, is_dir: bool = False) -> IgnoreMatch | None:
        resolved: Path = path.resolve()
        if resolved == self.root or not resolved.is_relative_to(self.root):
            return None

        ancestor_git_dirs = self._ancestor_git_dirs()
        parts: tuple[str, ...] = resolved.relative_to(self.root).parts
        current: Path = self.root
        for index, part in enumerate(parts):
            current = current / part
            current_is_dir: bool = True if index < len(parts) - 1 else is_dir
            match = self._match_entry(current, current_is_dir, ancestor_git_dirs)
            if match is not None:
                return match
        return None


    def is_ignored(self, path: Path, *, is_dir: bool = False) -> bool:
        return self.explain_ignored(path, is_dir=is_dir) is not None
