"""Versions of Go modules."""

from __future__ import annotations

from dataclasses import dataclass
from functools import total_ordering

from ..javascript.semver import SemVer


@total_ordering
@dataclass(frozen=True)
class GoVersion:
    text: str  # such as v1.2.3 or v2.0.0+incompatible
    semver: SemVer

    @classmethod
    def parse(cls, text: str) -> GoVersion:
        """Raises ``ValueError`` if this is not a complete version."""
        if not text.startswith("v"):
            raise ValueError(f"invalid version {text!r}")
        return cls(text, SemVer.parse(text[1:]))

    @property
    def release(self) -> tuple[int, int, int]:
        return self.semver.release

    @property
    def is_stable(self) -> bool:
        return not self.semver.prerelease

    def __lt__(self, other: GoVersion) -> bool:
        return (self.semver, self.text) < (other.semver, other.text)

    def __str__(self) -> str:
        return self.text
