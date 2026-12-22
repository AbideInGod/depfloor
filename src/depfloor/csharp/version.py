"""NuGet's versions."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import total_ordering

VERSION = re.compile(
    r"(\d{1,10})(?:\.(\d{1,10}))?(?:\.(\d{1,10}))?(?:\.(\d{1,10}))?"
    r"(?:-([0-9A-Za-z.-]{1,200}))?(?:\+[0-9A-Za-z.-]{1,200})?"
)


@total_ordering
@dataclass(frozen=True)
class NugetVersion:
    release: tuple[int, int, int, int]
    prerelease: str = ""  # in lower case
    text: str = field(default="", compare=False)

    @classmethod
    def parse(cls, text: str) -> NugetVersion:
        """Raises ``ValueError``."""
        match = VERSION.fullmatch(text)
        if not match:
            raise ValueError(f"invalid version {text!r}")
        major, minor, patch, revision = (int(part or 0) for part in match.groups()[:4])
        return cls((major, minor, patch, revision), (match[5] or "").lower(), text)

    def _key(self) -> tuple[tuple[int, ...], bool, list[tuple[bool, int, str]]]:
        parts = [
            (not part.isdecimal(), int(part) if part.isdecimal() else 0, part)
            for part in self.prerelease.split(".")
        ]
        return self.release, not self.prerelease, parts

    def __lt__(self, other: NugetVersion) -> bool:
        return self._key() < other._key()

    def __str__(self) -> str:
        return self.text.partition("+")[0]


def lowest(declared: str) -> NugetVersion:
    """The version that NuGet picks for ``1.0``, ``[1.0]`` or ``[1.0, 2.0)``.

    Raises ``ValueError`` with the reason if that is not clear.
    """
    text = declared.strip()
    if "*" in text:
        raise ValueError(f"the build picks the version for {declared}")
    if text[:1] in ("[", "("):
        text = text[1:].rstrip("])").partition(",")[0].strip()
        if not text or declared.strip()[0] == "(":
            raise ValueError(f"{declared} does not name a lowest version")
    try:
        return NugetVersion.parse(text)
    except ValueError as exc:
        raise ValueError(f"{declared or 'an empty version'} is not a version") from exc


def allows(declared: str, version: NugetVersion) -> bool:
    """Whether the version is not above the end of a range such as ``[1.0, 2.0)``.

    Raises ``ValueError``.
    """
    text = declared.strip()
    if text[:1] not in ("[", "("):
        return True
    first, comma, last = text[1:].rstrip("])").partition(",")
    last = last.strip() if comma else first.strip()
    if not last:
        return True
    try:
        end = NugetVersion.parse(last)
    except ValueError as exc:
        raise ValueError(f"{declared} is not a version") from exc
    return version < end or (version == end and text.endswith("]"))
