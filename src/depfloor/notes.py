"""Find what the makers of a package say about a change, in their release notes on GitHub."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from .check import Result
from .index import PackageIndexError, get

MAX_ANSWER = 20 * 1024 * 1024
MAX_LINES = 2
MAX_READ = 200
MAX_LENGTH = 300
REPOSITORY = re.compile(r"github\.com[/:]([\w.-]{1,100})/([\w.-]{1,100}?)(?:\.git)?(?:[/#?\s]|$)")
# The keys of links that lead to the code, the best first.
LINKS = ("source", "repository", "source code", "code", "github", "homepage", "home", "changelog")
FILES = ("CHANGELOG.md", "CHANGES.md", "CHANGES.rst", "CHANGELOG.rst", "HISTORY.md", "HISTORY.rst")
API = "https://api.github.com/repos/"
RAW = "https://raw.githubusercontent.com/"


@dataclass
class Note:
    version: str
    url: str
    lines: list[str] = field(default_factory=list)  # those about the name; may be none


Fetch = Callable[[str], bytes]


def _fetch(url: str) -> bytes:
    headers = {"Accept": "application/json"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if url.startswith(API) and token:  # More questions are allowed with it.
        headers["Authorization"] = f"Bearer {token}"
    return get(url, MAX_ANSWER, headers)[0]


def _json(fetch: Fetch, url: str) -> Any:
    try:
        return json.loads(fetch(url))
    except (ValueError, RecursionError) as exc:
        raise PackageIndexError(f"{url} sent an invalid answer") from exc


def repository(package: str, language: str, fetch: Fetch = _fetch) -> str | None:
    """OWNER/NAME on GitHub, if the registry names one."""
    if language == "python":
        info = _json(fetch, f"https://pypi.org/pypi/{quote(package, safe='')}/json")
        info = info.get("info") if isinstance(info, dict) else None
        links = (info or {}).get("project_urls") or {}
        links = (
            {str(k).lower(): str(v) for k, v in links.items()} if isinstance(links, dict) else {}
        )
        ordered = [links[k] for k in LINKS if k in links]
        ordered += [str((info or {}).get("home_page") or ""), *links.values()]
    elif language == "javascript":
        found = _json(fetch, f"https://registry.npmjs.org/{quote(package, safe='@')}/latest")
        source = found.get("repository") if isinstance(found, dict) else None
        ordered = [str(source.get("url") if isinstance(source, dict) else source)]
        if ordered[0].startswith("github:"):
            ordered = ["github.com/" + ordered[0][7:]]
    elif language == "rust":
        found = _json(fetch, f"https://crates.io/api/v1/crates/{quote(package, safe='')}")
        crate = found.get("crate") if isinstance(found, dict) else None
        ordered = [str((crate or {}).get("repository"))]
    elif language == "go":
        ordered = [package + "/"]
    else:
        return None
    for link in ordered:
        if (match := REPOSITORY.search(link)) and match[1].lower() not in ("sponsors", "orgs"):
            return f"{match[1]}/{match[2]}"
    return None


class Notes:
    def __init__(self, language: str, fetch: Fetch = _fetch) -> None:
        self.language = language
        self.fetch = fetch
        self._releases: dict[str, tuple[str, dict[str, tuple[str, str]]]] = {}
        self._files: dict[str, tuple[str, str]] = {}

    def about(self, package: str, version: str, word: str) -> Note | None:
        """What was said about ``word`` in the notes of a version."""
        if package not in self._releases:
            self._releases[package] = self._read(package)
        source, releases = self._releases[package]
        if not source:
            return None
        text, url = releases.get(version, ("", ""))
        if not text or not _mentions(text, word):
            if package not in self._files:
                self._files[package] = self._changelog(source)
            whole, place = self._files[package]
            section = _section(whole, version)
            if section and (_mentions(section, word) or not text):
                text, url = section, place
        return Note(version, url, _about(text, word)) if url else None

    def _read(self, package: str) -> tuple[str, dict[str, tuple[str, str]]]:
        source = repository(package, self.language, self.fetch)
        if source is None:
            return "", {}
        found: dict[str, tuple[str, str]] = {}
        try:
            entries = _json(self.fetch, f"{API}{source}/releases?per_page=100")
        except PackageIndexError:
            entries = []
        name = re.escape(package.rpartition("/")[2])
        for entry in entries if isinstance(entries, list) else []:
            tag = str(entry.get("tag_name", "")) if isinstance(entry, dict) else ""
            # A repository can have several packages, each with its own versions.
            match = re.fullmatch(rf"(?:(?:.*/)?{name}[-@_/=]*|release[-_/])?v?(\d[\w.+-]*)", tag)
            if match:
                url = f"https://github.com/{source}/releases/tag/{quote(tag, safe='@')}"
                found.setdefault(match[1], (str(entry.get("body") or ""), url))
        return source, found

    def _changelog(self, source: str) -> tuple[str, str]:
        for name in FILES:
            try:
                data = self.fetch(f"{RAW}{source}/HEAD/{name}")
            except PackageIndexError as exc:
                if str(exc).startswith("HTTP 404"):
                    continue
                break
            return data.decode("utf-8", "replace"), f"https://github.com/{source}/blob/HEAD/{name}"
        return "", ""


def _mentions(text: str, word: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text) is not None


CHANGED = re.compile(r"remov|renam|replac|deprecat|drop|delet|no longer|instead|moved?\b", re.I)
CODE = re.compile(r"^(?:import|from|const|let|var|return)\b|[;{]$")


def _about(text: str, word: str) -> list[str]:
    """The lines about it, first those that say that something is gone."""
    found = []
    for line in text.splitlines():
        if not _mentions(line, word):
            continue
        clean = re.sub(r"\[([^\[\]]{1,200})\]\([^()\s]{1,500}\)", r"\1", line[:2000])
        clean = " ".join(re.sub(r"^[\s*#>|-]+", "", clean).split())
        if len(clean) <= len(word) + 4 or CODE.search(clean):
            continue
        found.append(clean if len(clean) <= MAX_LENGTH else clean[: MAX_LENGTH - 3] + "...")
        if len(found) == MAX_READ:
            break
    about = [line for line in found if CHANGED.search(line)]
    return (about or found[:1])[:MAX_LINES]


def _section(text: str, version: str) -> str:
    """The part of a list of changes from the heading of a version to the next."""
    number = r"\[?v?(?:Version\s+|Release\s+)?\[?v?(\d+(?:\.\d+)+[\w.+-]*)"
    inside: list[str] = []
    is_inside = False
    for line in text.splitlines():
        match = re.match(rf"(#{{1,4}}\s+)?(?:[\w@/-]+\s+)?{number}", line, re.IGNORECASE)
        rest = line[match.end() :].partition("(")[0] if match else ""
        if match and (match[1] or re.fullmatch(r"[\W\d]*", rest)):
            if is_inside:
                break
            is_inside = match[2].rstrip(".-") == version
            continue
        if is_inside:
            inside.append(line)
    return "\n".join(inside)


def add(result: Result, language: str, fetch: Fetch = _fetch) -> None:
    """Add to each finding with a known release what its notes say about the name."""
    notes = Notes(language, fetch)
    failed: set[str] = set()
    for finding in result.findings:
        if finding.kind != "removed" or not finding.boundary or finding.package in failed:
            continue
        keyword = finding.symbol.keyword
        word = keyword if isinstance(keyword, str) else finding.symbol.path[-1]
        try:
            finding.note = notes.about(finding.package, str(finding.boundary), str(word))
        except PackageIndexError as exc:
            failed.add(finding.package)
            result.notes.append(f"no release notes of {finding.package}: {exc}")
