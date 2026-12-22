"""Versions and constraints as pub understands them (the package pub_semver)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import total_ordering

VERSION = re.compile(
    r"(\d{1,18})\.(\d{1,18})\.(\d{1,18})(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*+))?+"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*+))?+"
)
MAX_CONSTRAINT = 500  # characters

Part = tuple[bool, int, str]


def _parts(text: str | None) -> tuple[Part, ...]:
    """Numbers come before words."""
    if not text:
        return ()
    return tuple(
        (False, int(p), "") if p.isdigit() and len(p) < 100 else (True, 0, p)
        for p in text.split(".")
    )


@total_ordering
@dataclass(frozen=True)
class DartVersion:
    release: tuple[int, int, int]
    prerelease: tuple[Part, ...] = ()
    build: tuple[Part, ...] = ()  # unlike elsewhere, it counts: 1.0.0+1 comes after 1.0.0
    text: str = field(default="", compare=False)

    @classmethod
    def parse(cls, text: str) -> DartVersion:
        """Raises ``ValueError`` if ``text`` is not a complete version."""
        match = VERSION.fullmatch(text)
        if not match:
            raise ValueError("invalid version")
        release = int(match[1]), int(match[2]), int(match[3])
        return cls(release, _parts(match[4]), _parts(match[5]), text)

    def __lt__(self, other: DartVersion) -> bool:
        return self._key < other._key

    @property
    def _key(self) -> tuple[tuple[int, int, int], bool, tuple[Part, ...], tuple[Part, ...]]:
        return self.release, not self.prerelease, self.prerelease, self.build

    def __str__(self) -> str:
        return self.text or ".".join(map(str, self.release))


def _first_of(release: tuple[int, int, int]) -> DartVersion:
    """Comes before every prerelease that has a name."""
    return DartVersion(release, ((False, 0, ""),), (), ".".join(map(str, release)) + "-0")


@dataclass(frozen=True)
class Constraint:
    text: str
    low: DartVersion | None = None
    includes_low: bool = True
    high: DartVersion | None = None
    includes_high: bool = False

    @classmethod
    def parse(cls, text: str) -> Constraint:
        """Raises ``ValueError`` if pub would not accept it."""
        rest = text.strip()
        if not rest or len(rest) > MAX_CONSTRAINT:
            raise ValueError("invalid constraint")
        if rest == "any":
            return cls(text)
        if rest.startswith("^"):
            low = DartVersion.parse(rest[1:].strip())
            major, minor, _ = low.release
            # Also ^0.0.1 allows everything before 0.1.0, which npm would not.
            return cls(
                text, low, True, _first_of((major + 1, 0, 0) if major else (0, minor + 1, 0))
            )
        found = cls(text)
        while rest:
            operator = re.match(r"[<>]=?|", rest)
            sign = operator[0] if operator else ""
            rest = rest[len(sign) :].lstrip()
            match = VERSION.match(rest)
            if not match:
                raise ValueError("invalid constraint")
            version = DartVersion.parse(match[0])
            rest = rest[match.end() :].lstrip()
            if sign != "<" and sign != "<=":
                found = found._above(version, sign != ">")
            if sign != ">" and sign != ">=":
                found = found._below(version, sign != "<")
        least = found.low
        high = found.high
        if high and not found.includes_high and not high.prerelease and not high.build:
            same = least is not None and least.prerelease and least.release == high.release
            if not same:
                high = _first_of(high.release)
        return cls(text, least, found.includes_low, high, found.includes_high)

    def _above(self, version: DartVersion, included: bool) -> Constraint:
        if self.low is not None and (version, not included) < (self.low, not self.includes_low):
            return self
        return Constraint(self.text, version, included, self.high, self.includes_high)

    def _below(self, version: DartVersion, included: bool) -> Constraint:
        if self.high is not None and (self.high, self.includes_high) < (version, included):
            return self
        return Constraint(self.text, self.low, self.includes_low, version, included)

    @property
    def has_floor(self) -> bool:
        return self.low is not None and self.low.release != (0, 0, 0)

    def allows(self, version: DartVersion) -> bool:
        if self.low and (version < self.low or (version == self.low and not self.includes_low)):
            return False
        return not self.high or (
            version < self.high or (version == self.high and self.includes_high)
        )

    def filter(self, versions: Iterable[DartVersion]) -> list[DartVersion]:
        """Like pub, with prereleases only if nothing else is allowed."""
        allowed = sorted(v for v in versions if self.allows(v))
        return [v for v in allowed if not v.prerelease] or allowed


NULL_SAFETY = DartVersion((2, 12, 0), ((False, 0, ""),))


def runs_on(declared: str | None, project: Constraint | None) -> bool:
    """Whether a release for the SDKs in ``declared`` can be used in the project at all.

    Pub never picks other releases. If anything is unclear, the answer is yes.
    """
    if project is None or project.low is None or project.low < NULL_SAFETY:
        return True
    try:
        wanted = Constraint.parse(declared) if declared is not None else None
    except ValueError:
        return True
    if wanted is None:
        return False  # It is from before Dart 2.
    if wanted.low is not None and not wanted.low < NULL_SAFETY:
        # Dart 3 also runs what was made for Dart 2 with null safety.
        dart2 = DartVersion((3, 0, 0), ((False, 0, ""),))
        return wanted.high in (None, dart2) or not wanted.high < project.low
    return wanted.high is None or not wanted.high < project.low
