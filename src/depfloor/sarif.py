"""Write results in the format that GitHub's Security tab and many editors read."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import quote

from . import __version__
from .check import Result
from .usage import Usage

SITE = "https://github.com/AbideInGod/depfloor"
MAX_RESULTS = 5_000  # GitHub refuses more than 25,000, and shows 5,000.
RULES = {
    "too-new": ("Missing in the oldest allowed version", "error"),
    "removed": ("Removed in a newer version", "error"),
    "undefined": ("Not defined by the language", "error"),
    "gap": ("Missing in some allowed versions", "error"),
    "passing": ("Only in some allowed versions", "error"),
    "deprecated": ("Deprecated by its maker", "warning"),
    "absent": ("In none of the allowed versions", "warning"),
    "unlisted": ("Imported, but not listed as a dependency", "warning"),
}


def _location(usage: Usage, root: Path) -> dict[str, Any]:
    path = usage.path
    shown = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
    place: dict[str, Any] = {"artifactLocation": {"uri": quote(shown), "uriBaseId": "%SRCROOT%"}}
    # The lines of a notebook's cell are not those of its file.
    line, column = (1, 1) if usage.cell else (usage.line, max(1, usage.column))
    place["region"] = {"startLine": line, "startColumn": column}
    return {"physicalLocation": place}


def build(
    results: Iterable[Result], root: Path, texts: Any, warned: Any, name: str, is_complete: bool
) -> dict[str, Any]:
    """``texts`` explains a finding, and ``warned`` lists the warnings of a result."""
    entries: list[dict[str, Any]] = []

    def add(kind: str, name: str, text: str, usages: list[Usage]) -> None:
        for usage in usages:
            place = _location(usage, root)
            where = f" (cell {usage.cell}, line {usage.line})" if usage.cell else ""
            uri = place["physicalLocation"]["artifactLocation"]["uri"]
            # The same after lines above it changed.
            known = hashlib.sha256(f"{kind} {name} {uri}".encode()).hexdigest()
            entries.append(
                {
                    "ruleId": kind,
                    "level": RULES[kind][1],
                    "message": {"text": text + where},
                    "locations": [place],
                    "partialFingerprints": {"depfloor/v1": known},
                }
            )

    for result in results:
        for finding in result.findings:
            what = f"{finding.package} {finding.symbol}"
            add(finding.kind, what, texts(finding), finding.usages)
        for kind, what, text, usages in warned(result):
            add(kind, what, text, usages)
    rules = [
        {
            "id": key,
            "shortDescription": {"text": title},
            "helpUri": f"{SITE}#readme",
            "defaultConfiguration": {"level": level},
        }
        for key, (title, level) in RULES.items()
    ]
    driver = {
        "name": "depfloor",
        "semanticVersion": __version__,
        "informationUri": SITE,
        "rules": rules,
    }
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": driver},
                "automationDetails": {"id": name},
                "invocations": [{"executionSuccessful": is_complete}],
                "results": entries[:MAX_RESULTS],
            }
        ],
    }
