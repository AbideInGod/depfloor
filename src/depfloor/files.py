"""Read files of a project, which can be somebody else's, with care."""

from __future__ import annotations

import re
import stat
from bisect import bisect_right
from pathlib import Path

MAX_MANIFEST = 10 * 1024 * 1024
MAX_SOURCE = 10 * 1024 * 1024


def line_and_column(starts: list[int], position: int) -> tuple[int, int]:
    """Both count from 1; ``starts`` is what ``line_starts`` returns."""
    line = bisect_right(starts, position)
    return line, position - starts[line - 1] + 1


def line_starts(text: str) -> list[int]:
    return [0, *(match.end() for match in re.finditer("\n", text))]


def read_source(path: Path, limit: int = MAX_SOURCE) -> bytes:
    """Raises ``OSError`` for what is too large, or never ends, such as a link to a device."""
    status = path.stat()
    if not stat.S_ISREG(status.st_mode):
        raise OSError(f"{path.name} is not a regular file")
    if status.st_size > limit:
        raise OSError(f"{path.name} is larger than {limit // 2**20} MB")
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise OSError(f"{path.name} is larger than {limit // 2**20} MB")
    return data


def read_inside(root: Path, name: str, limit: int = MAX_MANIFEST) -> bytes:
    """A file directly in the project.

    A link in somebody else's project could lead to a file with secrets, and a message
    about what is wrong in there would show them. So it must not lead out of the project.
    """
    path = root / name
    if not path.resolve().is_relative_to(root.resolve()):
        raise OSError(f"{name} is a link to a file outside of the project")
    return read_source(path, limit)
