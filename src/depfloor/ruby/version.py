"""Versions and requirements as RubyGems understands them."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import total_ordering
from itertools import zip_longest

VERSION = re.compile(
    r"[0-9]{1,18}(?:\.[0-9a-zA-Z]{1,40}){0,20}(?:-[0-9A-Za-z-]{1,40}(?:\.[0-9A-Za-z-]{1,40}){0,20})?"
)
REQUIREMENT = re.compile(r"\s*(~>|[<>!]=|[<>=])?\s*(\S+)\s*")
MAX_CONDITIONS = 100

Segment = int | str


@total_ordering
@dataclass(frozen=True, eq=False)
class GemVersion:
    segments: tuple[Segment, ...]
    text: str = ""

    @classmethod
    def parse(cls, text: str) -> GemVersion:
        """Raises ``ValueError`` if RubyGems would refuse it."""
        text = text.strip()
        if not VERSION.fullmatch(text):
            raise ValueError(f"invalid version {text!r}")
        found = re.findall(r"[0-9]+|[a-zA-Z]+", text.replace("-", ".pre."))
        return cls(tuple(int(s) if s.isdigit() else s for s in found), text)

    @property
    def _numbers(self) -> tuple[int, ...]:
        """What comes before the first letters."""
        found = []
        for segment in self.segments:
            if isinstance(segment, str):
                break
            found.append(segment)
        return tuple(found)

    @property
    def canonical(self) -> tuple[Segment, ...]:
        """Without zeros at the end, and before the first letters, which mean nothing."""
        numbers = self._numbers
        return _stripped(numbers) + _stripped(self.segments[len(numbers) :])

    @property
    def release(self) -> tuple[int, ...]:
        """At least three numbers, without what makes it a prerelease."""
        numbers = self._numbers
        return numbers + (0,) * (3 - len(numbers))

    @property
    def is_prerelease(self) -> bool:
        return any(isinstance(s, str) for s in self.segments)

    @property
    def is_stable(self) -> bool:
        return not self.is_prerelease

    def without_prerelease(self) -> GemVersion:
        return GemVersion(self._numbers) if self.is_prerelease else self

    def bump(self) -> GemVersion:
        """The first version that ``~>`` does not allow."""
        numbers = self._numbers
        kept = numbers[:-1] if len(numbers) > 1 else numbers
        return GemVersion((*kept[:-1], kept[-1] + 1))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, GemVersion) and self.canonical == other.canonical

    def __hash__(self) -> int:
        return hash(self.canonical)

    def __lt__(self, other: GemVersion) -> bool:
        for mine, theirs in zip_longest(self.canonical, other.canonical, fillvalue=0):
            if mine == theirs:
                continue
            if isinstance(mine, str) and isinstance(theirs, str):
                return mine < theirs
            if isinstance(mine, int) and isinstance(theirs, int):
                return mine < theirs
            return isinstance(mine, str)  # Letters come before numbers.
        return False

    def __str__(self) -> str:
        return self.text or ".".join(map(str, self.segments))


def _stripped(segments: tuple[Segment, ...]) -> tuple[Segment, ...]:
    end = len(segments)
    while end and segments[end - 1] == 0:
        end -= 1
    return segments[:end]


@dataclass(frozen=True)
class Condition:
    operator: str
    version: GemVersion

    def allows(self, version: GemVersion) -> bool:
        match self.operator:
            case ">=":
                return version >= self.version
            case ">":
                return version > self.version
            case "<":
                return version < self.version
            case "<=":
                return version <= self.version
            case "!=":
                return version != self.version
            case "~>":
                below = version.without_prerelease() < self.version.bump()
                return version >= self.version and below
        return version == self.version


@dataclass(frozen=True)
class Requirement:
    """Conditions that must all hold."""

    text: str
    conditions: list[Condition] = field(hash=False)

    @classmethod
    def parse(cls, parts: Iterable[str]) -> Requirement:
        """Raises ``ValueError`` if one of them is not a requirement."""
        conditions: list[Condition] = []
        texts: list[str] = []
        for part in parts:
            # A string can only have one, but the index and older tools join them.
            for piece in part.split(","):
                match = REQUIREMENT.fullmatch(piece)
                if not match or len(conditions) >= MAX_CONDITIONS:
                    raise ValueError(f"invalid requirement {part!r}")
                conditions.append(Condition(match[1] or "=", GemVersion.parse(match[2])))
                texts.append(piece.strip())
        return cls(", ".join(texts) or ">= 0", conditions)

    @property
    def has_floor(self) -> bool:
        return any(
            c.operator in ("=", ">", ">=", "~>") and c.version.canonical for c in self.conditions
        )

    @property
    def exact(self) -> GemVersion | None:
        return next((c.version for c in self.conditions if c.operator == "="), None)

    def allows(self, version: GemVersion) -> bool:
        if version.is_prerelease and not any(c.version.is_prerelease for c in self.conditions):
            return False
        return all(c.allows(version) for c in self.conditions)

    def filter(self, versions: Iterable[GemVersion]) -> list[GemVersion]:
        return sorted(v for v in versions if self.allows(v))
