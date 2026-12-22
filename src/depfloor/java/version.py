"""Versions of Maven packages."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import total_ordering

VERSION = re.compile(
    r"[vV]?(\d{1,18}(?:\.\d{1,18}){0,7})(?:[.\-_+]?([A-Za-z][\w.+-]*|\d[\w.+-]*))?"
)
UNSTABLE = re.compile(
    r"(?:^|[^a-z])(?:alpha|beta|rc|cr|m|milestone|snapshot|preview|pre|ea|eap|dev|canary|nightly"
    r"|test|a|b)(?![a-z])",
    re.IGNORECASE,
)
PLAIN = {"", "final", "ga", "release"}
SERVICE_PACK = re.compile(r"sp[.-]?(\d{0,6})", re.IGNORECASE)
DATED = re.compile(r"v(\d{8,14})")  # 9.4.50.v20221201
MAX_LENGTH = 200


@total_ordering
@dataclass(frozen=True)
class MavenVersion:
    text: str
    release: tuple[int, ...]
    is_stable: bool
    flavour: str  # such as "jre8": other builds of the same code
    extra: int  # orders what has the same numbers

    @classmethod
    def parse(cls, text: str) -> MavenVersion:
        """Raises ``ValueError`` if it does not begin with a number."""
        match = VERSION.fullmatch(text) if len(text) <= MAX_LENGTH else None
        if not match:
            raise ValueError(f"{text[:MAX_LENGTH]} is not a version")
        numbers = tuple(int(n) for n in match[1].split("."))
        suffix = (match[2] or "").lower()
        if UNSTABLE.search(suffix):
            return cls(text, numbers, False, "", -1)
        if pack := SERVICE_PACK.fullmatch(suffix):
            return cls(text, numbers, True, "", int(pack[1] or 1))
        if dated := DATED.fullmatch(suffix):
            return cls(text, numbers, True, "", int(dated[1]))
        return cls(text, numbers, True, "" if suffix in PLAIN else suffix, 0)

    def _key(self) -> tuple[tuple[int, ...], int, str, str]:
        numbers = self.release
        while numbers and not numbers[-1]:
            numbers = numbers[:-1]
        return numbers, self.extra, self.flavour, self.text

    def __lt__(self, other: MavenVersion) -> bool:
        return self._key() < other._key()

    def __str__(self) -> str:
        return self.text


def upgrades(
    current: MavenVersion, listed: list[str], any_major: bool = False
) -> list[MavenVersion]:
    """The current version and the newer stable ones of the same kind and major version."""
    found = {current}
    for text in listed:
        try:
            version = MavenVersion.parse(text)
        except ValueError:
            continue
        if (
            version.is_stable
            and (any_major or version.release[0] == current.release[0])
            and version.flavour == current.flavour
            and version._key()[:2] > current._key()[:2]
        ):
            found.add(version)
    return sorted(found)
