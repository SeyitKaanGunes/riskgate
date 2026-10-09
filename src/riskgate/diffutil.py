"""Unified diff parsing (git flavour) and a thin ``git diff`` wrapper.

The parser counts hunk lines from the ``@@`` header, so content lines that look like headers
(``--- a SQL comment`` removed from a file) are never mistaken for the next file.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from typing import Literal

ChangeStatus = Literal["added", "modified", "deleted", "renamed"]

DEV_NULL = "/dev/null"
_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


class DiffError(RuntimeError):
    """``git diff`` could not be run or failed."""


@dataclass
class FileChange:
    path: str
    old_path: str | None
    status: ChangeStatus
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    binary: bool = False

    @property
    def touched_paths(self) -> list[str]:
        """The new path plus, for renames and copies, the source path."""
        if self.old_path and self.old_path != self.path:
            return [self.path, self.old_path]
        return [self.path]


@dataclass
class _Block:
    """Header facts collected for one file before it becomes a ``FileChange``."""

    header_old: str | None = None
    header_new: str | None = None
    minus: str | None = None
    plus: str | None = None
    rename_from: str | None = None
    rename_to: str | None = None
    copy_from: str | None = None
    copy_to: str | None = None
    new_file: bool = False
    deleted_file: bool = False
    binary: bool = False
    has_hunks: bool = False
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)

    def to_change(self) -> FileChange | None:
        old = self.rename_from or self.copy_from or _real(self.minus) or self.header_old
        new = self.rename_to or self.copy_to or _real(self.plus) or self.header_new
        common = {"added": self.added, "removed": self.removed, "binary": self.binary}
        if self.deleted_file or self.plus == DEV_NULL:
            return FileChange(path=old, old_path=None, status="deleted", **common) if old else None
        if new is None:
            return None
        if self.copy_to:
            return FileChange(path=new, old_path=self.copy_from, status="added", **common)
        if self.new_file or self.minus == DEV_NULL:
            return FileChange(path=new, old_path=None, status="added", **common)
        if old is not None and old != new:
            return FileChange(path=new, old_path=old, status="renamed", **common)
        return FileChange(path=new, old_path=None, status="modified", **common)


def _real(path: str | None) -> str | None:
    return None if path == DEV_NULL else path


class _Parser:
    def __init__(self) -> None:
        self.changes: list[FileChange] = []
        self.block: _Block | None = None
        self.old_left = 0
        self.new_left = 0

    def feed(self, line: str) -> None:
        if (self.old_left > 0 or self.new_left > 0) and self._hunk_line(line):
            return
        if line.startswith("diff --git "):
            self._start(_git_header(line[len("diff --git ") :]))
        elif line.startswith("--- "):
            if self.block is None or self.block.has_hunks or self.block.minus is not None:
                self._start(_Block())
            self._current().minus = _header_path(line[4:], "a/")
        elif line.startswith("+++ "):
            self._current().plus = _header_path(line[4:], "b/")
        elif line.startswith("@@"):
            self._hunk_header(line)
        elif self.block is not None:
            self._extended_header(self.block, line)

    def finish(self) -> list[FileChange]:
        self._flush()
        return self.changes

    def _current(self) -> _Block:
        if self.block is None:
            self.block = _Block()
        return self.block

    def _start(self, block: _Block) -> None:
        self._flush()
        self.block = block

    def _flush(self) -> None:
        if self.block is not None and (change := self.block.to_change()) is not None:
            self.changes.append(change)
        self.block = None
        self.old_left = self.new_left = 0

    def _hunk_header(self, line: str) -> None:
        match = _HUNK_HEADER.match(line)
        if match is None:
            return
        old_count, new_count = match.groups()
        self.old_left = 1 if old_count is None else int(old_count)
        self.new_left = 1 if new_count is None else int(new_count)
        self._current().has_hunks = True

    def _hunk_line(self, line: str) -> bool:
        """Consume one line inside a hunk; False if the hunk ended early (truncated diff)."""
        block = self._current()
        tag = line[:1]
        if tag == "\\":  # "\ No newline at end of file"
            return True
        if tag == "+":
            block.added.append(line[1:])
            self.new_left -= 1
        elif tag == "-":
            block.removed.append(line[1:])
            self.old_left -= 1
        elif tag == " " or line == "":
            self.old_left -= 1
            self.new_left -= 1
        else:
            self.old_left = self.new_left = 0
            return False
        return True

    @staticmethod
    def _extended_header(block: _Block, line: str) -> None:
        if line.startswith("new file mode"):
            block.new_file = True
        elif line.startswith("deleted file mode"):
            block.deleted_file = True
        elif line.startswith("rename from "):
            block.rename_from = _plain_path(line[len("rename from ") :])
        elif line.startswith("rename to "):
            block.rename_to = _plain_path(line[len("rename to ") :])
        elif line.startswith("copy from "):
            block.copy_from = _plain_path(line[len("copy from ") :])
        elif line.startswith("copy to "):
            block.copy_to = _plain_path(line[len("copy to ") :])
        elif line.startswith("GIT binary patch"):
            block.binary = True
        elif line.startswith("Binary files ") and line.endswith(" differ"):
            block.binary = True
            if line.startswith(f"Binary files {DEV_NULL} and "):
                block.minus = DEV_NULL
            if line.endswith(f" and {DEV_NULL} differ"):
                block.plus = DEV_NULL


def parse_unified_diff(text: str) -> list[FileChange]:
    """Parse a (git) unified diff into per-file changes. Accepts LF and CRLF line endings."""
    parser = _Parser()
    for line in text.split("\n"):
        parser.feed(line[:-1] if line.endswith("\r") else line)
    return parser.finish()


def git_diff(base: str, head: str = "HEAD", cwd: str = ".") -> str:
    """Return ``git diff base...head`` (changes on head since the merge base) with rename detection."""
    for ref in (base, head):
        if not ref or ref.startswith("-"):
            raise DiffError(f"invalid git revision {ref!r}")
    command = [
        "git",
        "diff",
        "--no-color",
        "--no-ext-diff",
        "-M",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        f"{base}...{head}",
        "--",
    ]
    try:
        result = subprocess.run(command, cwd=cwd, capture_output=True, check=False)
    except OSError as exc:
        raise DiffError(f"cannot run git: {exc}") from exc
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise DiffError(f"git diff {base}...{head} failed with exit code {result.returncode}: {stderr}")
    return result.stdout.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- path helpers


def _git_header(rest: str) -> _Block:
    """Paths from ``diff --git a/<old> b/<new>``; they are ambiguous when unquoted and containing spaces."""
    old: str | None
    new: str | None
    if rest.startswith('"'):
        quoted, remainder = _split_quoted(rest)
        old, new = _unquote(quoted), _plain_path(remainder.lstrip(" "))
    elif rest.endswith('"') and ' "' in rest:
        split = rest.index(' "')
        old, new = rest[:split], _unquote(rest[split + 1 :])
    else:
        old, new = _split_unquoted_pair(rest)
    return _Block(header_old=_strip_prefix(old, "a/"), header_new=_strip_prefix(new, "b/"))


def _split_unquoted_pair(rest: str) -> tuple[str | None, str | None]:
    half = len(rest) // 2
    if len(rest) % 2 == 1 and rest[half] == " " and rest[2:half] == rest[half + 3 :]:
        return rest[:half], rest[half + 1 :]
    split = rest.find(" b/")
    if split < 0:
        return None, None
    return rest[:split], rest[split + 1 :]


def _header_path(value: str, prefix: str) -> str:
    """Path from a ``---``/``+++`` line: quoted, or unquoted with an optional tab-separated suffix."""
    path = _unquote(_split_quoted(value)[0]) if value.startswith('"') else value.split("\t", 1)[0]
    return path if path == DEV_NULL else _strip_prefix(path, prefix) or path


def _plain_path(value: str) -> str:
    return _unquote(value) if value.startswith('"') else value


def _strip_prefix(path: str | None, prefix: str) -> str | None:
    if path is None or path == DEV_NULL:
        return path
    return path[len(prefix) :] if path.startswith(prefix) else path


def _split_quoted(text: str) -> tuple[str, str]:
    """Split ``"quoted" rest`` into the quoted token (with quotes) and the rest."""
    index = 1
    while index < len(text):
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == '"':
            return text[: index + 1], text[index + 1 :]
        index += 1
    return text, ""


def _unquote(token: str) -> str:
    """Decode a C-style quoted path as git writes it (octal escapes are UTF-8 bytes)."""
    if len(token) < 2 or not (token.startswith('"') and token.endswith('"')):
        return token
    body = token[1:-1]
    out = bytearray()
    index = 0
    while index < len(body):
        char = body[index]
        if char == "\\" and index + 1 < len(body):
            escape = body[index + 1]
            octal = body[index + 1 : index + 4]
            if len(octal) == 3 and all(digit in "01234567" for digit in octal):
                out.append(int(octal, 8) & 0xFF)
                index += 4
                continue
            out.append(_C_ESCAPES.get(escape, ord(escape) & 0xFF))
            index += 2
            continue
        out.extend(char.encode("utf-8"))
        index += 1
    return out.decode("utf-8", errors="replace")
