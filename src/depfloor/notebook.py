"""Read the Python code in a Jupyter notebook, as one module."""

from __future__ import annotations

import ast
import json
import re
import warnings
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .api import count_tokens
from .files import read_source

SUFFIX = ".ipynb"
MAX_NOTEBOOK = 100 * 1024 * 1024  # Most of it is usually pictures.
MAX_TOKENS = 1_000_000
# These run what comes after them as Python code.
PYTHON_CELLS = {"time", "timeit", "capture", "prun", "python", "python3", "py"}
MAGIC = re.compile(r"([ \t]*)(?:%|!|\?|.*\?\??[ \t]*$)")
ASSIGNED = re.compile(r"([ \t]*[\w.\[\], \t]+=[ \t]*)(?:%[a-zA-Z]|!).*")


@dataclass
class Notebook:
    source: str  # all cells, with each line where it was in its cell
    starts: list[int]  # the first line of each cell in it
    numbers: list[int]  # which cell of the notebook that is, counted from 1

    def place(self, line: int) -> tuple[int, int]:
        """The cell and the line in it."""
        index = bisect_right(self.starts, line) - 1
        return self.numbers[index], line - self.starts[index] + 1


def read(path: Path) -> Notebook:
    """Raises ``ValueError`` or ``SyntaxError``, which say what cannot be read."""
    try:
        content = json.loads(read_source(path, MAX_NOTEBOOK).decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ValueError("it is not a valid notebook") from exc
    if not isinstance(content, dict):
        raise ValueError("it is not a valid notebook")
    if not _is_python(content):
        return Notebook("", [1], [1])
    cells: Any = content.get("cells")
    if cells is None:  # Notebooks from before 2015.
        sheets = content.get("worksheets")
        cells = [
            cell
            for sheet in (sheets if isinstance(sheets, list) else [])
            if isinstance(sheet, dict)
            for cell in (sheet.get("cells") or [])
        ]
    if not isinstance(cells, list):
        raise ValueError("it is not a valid notebook")
    parts: list[str] = []
    starts, numbers = [], []
    line = 1
    for number, cell in enumerate(cells, 1):
        if not isinstance(cell, dict) or cell.get("cell_type") != "code":
            continue
        text = cell.get("source", cell.get("input", ""))
        text = "".join(map(str, text)) if isinstance(text, list) else str(text)
        text = _python(re.sub(r"\r\n?", "\n", text), number)
        starts.append(line)
        numbers.append(number)
        parts.append(text)
        line += text.count("\n") + 1
    return Notebook("\n".join(parts) + "\n", starts or [1], numbers or [1])


def _is_python(content: dict[str, Any]) -> bool:
    metadata = content.get("metadata")
    if not isinstance(metadata, dict):
        return True
    named = []
    for part, key in (("kernelspec", "language"), ("language_info", "name")):
        details = metadata.get(part)
        if isinstance(details, dict) and isinstance(details.get(key), str):
            named.append(details[key].lower())
    return not named or any("python" in name for name in named)


def _parses(text: str) -> bool:
    if count_tokens(text.encode("utf-8", "replace")) > MAX_TOKENS:
        raise ValueError("the notebook is too large")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            ast.parse(text)
        except (SyntaxError, ValueError):
            return False
    return True


def _python(text: str, number: int) -> str:
    """The cell without what only IPython understands."""
    lines = text.split("\n")
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    if first is None:
        return text
    if match := re.match(r"%%([\w.-]+)", lines[first].lstrip()):
        if match[1] not in PYTHON_CELLS:
            return "\n" * (len(lines) - 1)
        lines[first] = ""
        text = "\n".join(lines)
    if _parses(text):  # A line that starts with % can be the rest of a calculation.
        return text
    joined = False
    for index, line in enumerate(lines):
        if joined:
            joined = line.endswith("\\")
            lines[index] = ""
        elif match := ASSIGNED.fullmatch(line):
            lines[index] = f"{match[1]}None"
            joined = line.endswith("\\")
        elif match := MAGIC.match(line):
            lines[index] = f"{match[1]}pass"
            joined = line.endswith("\\")
    text = "\n".join(lines)
    if not _parses(text):
        raise SyntaxError(f"cell {number} is not valid Python")
    return text
