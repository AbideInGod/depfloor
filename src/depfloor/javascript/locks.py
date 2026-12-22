"""Read the lock files of Yarn, pnpm and Bun, which are not all JSON."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator

LOCKS = ("yarn.lock", "pnpm-lock.yaml", "bun.lock")
SECTIONS = ("dependencies", "devDependencies", "optionalDependencies")


def locked(name: str, text: str, inner: str) -> Iterator[tuple[str, str]]:
    """The names and versions. ``inner`` is the project's directory in the workspace.

    Raises ``ValueError`` if it cannot be read.
    """
    text = text.replace("\r\n", "\n")
    if name == "yarn.lock":
        return _yarn(text)
    return _pnpm(text, inner) if name == "pnpm-lock.yaml" else _bun(text)


def _yarn(text: str) -> Iterator[tuple[str, str]]:
    for block in re.split(r"\n(?=\S)", text):
        head, _, rest = block.partition("\n")
        version = re.search(r'^  "?version"?:? "?([^"\s]+)"?$', rest, re.MULTILINE)
        if head.startswith(("#", "__metadata")) or not version:
            continue
        names = re.findall(r'(?:^|[",]\s*)"?(@?[^@",\s]+)@', head)
        for name in dict.fromkeys(names):
            if version[1] != "0.0.0-use.local":
                yield name, version[1]


def _version(text: str) -> str:
    """Without the versions of other packages in parentheses, or after an underscore."""
    text = text.strip().strip("'\"")
    return re.split(r"[(_]", text, maxsplit=1)[0]


def _pnpm(text: str, inner: str) -> Iterator[tuple[str, str]]:
    """Only what the project itself needs, as the file says that apart from the rest."""
    lines = text.split("\n")
    parents: list[tuple[int, str]] = []
    several = any(line == "importers:" for line in lines)
    for line in lines:
        match = re.match(r"( *)('[^']*'|\"[^\"]*\"|[^\s:'\"#][^:]*):(?: (.*))?$", line)
        if not match:
            continue
        depth, key = len(match[1]), match[2].strip("'\"")
        while parents and parents[-1][0] >= depth:
            parents.pop()
        path = [name for _, name in parents]
        parents.append((depth, key))
        if several:
            if path[:2] != ["importers", inner]:
                continue
            path = path[2:]
        if not path or path[0] not in SECTIONS or not match[3]:
            continue
        if len(path) == 1:
            name, version = key, _version(match[3])
        elif len(path) == 2 and key == "version":
            name, version = path[1], _version(match[3])
        else:
            continue
        if re.match(r"\d", version):
            yield name, version


def _bun(text: str) -> Iterator[tuple[str, str]]:
    # It is JSON with commas at the ends of lists. No name or version has such text.
    content = json.loads(re.sub(r",(\s*[}\]])", r"\1", text))
    packages = content.get("packages") if isinstance(content, dict) else None
    for name, entry in packages.items() if isinstance(packages, dict) else ():
        known = entry[0] if isinstance(entry, list) and entry else None
        if isinstance(known, str) and known.startswith(f"{name}@"):
            version = known[len(name) + 1 :]
            if re.match(r"\d", version):
                yield name, version
