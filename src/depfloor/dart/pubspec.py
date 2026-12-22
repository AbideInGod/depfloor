"""Read the part of YAML that pubspec.yaml files are written in.

What is not understood is an error or None, never a guess.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

KEY = re.compile(r"""("[^"\\]*"|'[^']*'|[A-Za-z_$][^\s:#'"{}\[\],&*!|>%@`]*)[ \t]*:(?=\s|$)(.*)""")
PLAIN = re.compile(r"""[^\s'"{}\[\],&*!|>%@`#:?-][^\n]*|-?\d[^\n]*""")
MAX_LINES = 100_000


class PubspecError(ValueError):
    """The message has no text of the file."""


@dataclass
class Node:
    """The value of a key: what is on its line, and the lines below that are further right."""

    text: str = ""
    lines: list[tuple[int, str]] = field(default_factory=list)  # with their indentation

    @property
    def is_empty(self) -> bool:
        return not self.lines and self.text in ("", "~", "null")

    @property
    def scalar(self) -> str | None:
        """A simple value on one line, or None if it is something else."""
        return None if self.lines else scalar(self.text)

    @property
    def mapping(self) -> dict[str, Node] | None:
        """The values in a block, or None if it is something else."""
        if self.is_empty or (self.text == "{}" and not self.lines):
            return {}
        if self.text:
            return None
        try:
            return read_block(self.lines)
        except PubspecError:
            return None

    @property
    def items(self) -> list[str] | None:
        """A list of simple values, or None if it is something else."""
        found: list[str | None]
        if self.is_empty:
            return []
        if self.text:
            if self.lines or not re.fullmatch(r"\[[^\[\]]*\]", self.text):
                return None
            parts = [p.strip() for p in self.text[1:-1].split(",")]
            found = [scalar(p) for p in (parts[:-1] if parts[-1] == "" else parts)]
        else:
            level = self.lines[0][0]
            if any(i != level or not text.startswith("- ") for i, text in self.lines):
                return None
            found = [scalar(text[2:].strip()) for _, text in self.lines]
        return None if None in found else [f for f in found if f is not None]


def scalar(text: str) -> str | None:
    if re.fullmatch(r"'[^']*'|\"[^\"\\]*\"", text):
        return text[1:-1]
    if PLAIN.fullmatch(text) and ": " not in text and not text.endswith(":"):
        return text
    return None


def _without_comment(text: str) -> str:
    """A ``#`` starts a comment after a space, unless it is in quotes."""
    text = text.strip()
    if text[:1] in ("'", '"'):
        end = text.find(text[0], 1)
        if end > 0 and "\\" not in text[:end]:
            rest = text[end + 1 :]
            if not rest.strip() or re.match(r"\s+#", rest):
                return text[: end + 1]
        return text
    if text.startswith("#"):
        return ""
    return re.split(r"\s#", text, maxsplit=1)[0].rstrip()


def _lines(text: str) -> Iterator[tuple[int, str]]:
    lines = text.removeprefix("\ufeff").splitlines()
    if len(lines) > MAX_LINES:
        raise PubspecError("it has too many lines")
    for line in lines:
        content = line.lstrip(" ")
        if content.strip() and not content.startswith("#"):
            yield len(line) - len(content), content.rstrip()


def read_block(lines: list[tuple[int, str]]) -> dict[str, Node]:
    found: dict[str, Node] = {}
    level = lines[0][0] if lines else 0
    node: Node | None = None
    ends = ""  # what closes a string or list of several lines
    for indentation, text in lines:
        if indentation < level:
            raise PubspecError("its indentation is not clear")
        if ends or indentation > level or (text.startswith("- ") and node and not node.text):
            if node is None:
                raise PubspecError("its indentation is not clear")
            node.lines.append((indentation, _without_comment(text)))
            if ends and _without_comment(text).rstrip(", ").endswith(ends):
                ends = ""
            continue
        match = KEY.fullmatch(text)
        if not match:
            raise PubspecError("it has a line that is not understood")
        key = match[1].strip("\"'")
        if key in found:
            raise PubspecError("it has the same key twice")
        node = found[key] = Node(_without_comment(match[2]))
        value = node.text
        if value[:1] in ("'", '"') and scalar(value) is None:
            closed = value.count(value[0]) > 1 and value.endswith(value[0])
            ends = "" if closed else value[0]
        elif value[:1] in ("{", "["):
            closer = {"{": "}", "[": "]"}[value[0]]
            ends = "" if value.endswith(closer) else closer
    if ends:
        raise PubspecError("a string or list has no end")
    return found


def read_pubspec(text: str) -> dict[str, Node]:
    lines = list(_lines(text))
    if lines and lines[0][1] == "---":
        lines = lines[1:]
    if lines and lines[-1][1] == "...":
        lines = lines[:-1]
    if any(t.startswith("\t") for _, t in lines):
        raise PubspecError("it is indented with tabs")
    if lines and lines[0][0]:
        raise PubspecError("its indentation is not clear")
    return read_block(lines)


def locked_versions(text: str) -> dict[str, str]:
    """The versions of the packages from a registry in a pubspec.lock."""
    packages = read_pubspec(text).get("packages", Node()).mapping
    if packages is None:
        raise PubspecError("its packages are not understood")
    found = {}
    for name, node in packages.items():
        details = node.mapping or {}
        version = details.get("version", Node()).scalar
        if version and details.get("source", Node()).scalar == "hosted":
            found[name] = version
    return found


@dataclass(frozen=True)
class Hosted:
    constraint: str


def dependency(name: str, node: Node) -> Hosted | str:
    """The constraint of a package from pub.dev, or why there is none."""
    if node.is_empty:
        return Hosted("any")
    if (value := node.scalar) is not None:
        return Hosted(value)
    details = node.mapping
    if details is None:
        return "is declared in a way that depfloor does not understand"
    for source in ("path", "git", "sdk"):
        if source in details:
            return {
                "path": "is a local path",
                "git": "comes from Git",
                "sdk": "is a part of an SDK",
            }[source]
    if "hosted" in details:
        hosted = details["hosted"]
        inner = hosted.mapping if hosted.scalar is None else {"url": hosted}
        if inner is None or set(inner) - {"name", "url"}:
            return "is declared in a way that depfloor does not understand"
        url = inner["url"].scalar if "url" in inner else "https://pub.dev"
        if (url or "").rstrip("/") not in ("https://pub.dev", "https://pub.dartlang.org"):
            return "does not come from pub.dev"
        if "name" in inner and inner["name"].scalar != name:
            return "is declared in a way that depfloor does not understand"
    if set(details) - {"hosted", "version"}:
        return "is declared in a way that depfloor does not understand"
    if "version" not in details:
        return Hosted("any")
    version = details["version"]
    value = "any" if version.is_empty else version.scalar
    return Hosted(value) if value else "is declared in a way that depfloor does not understand"
