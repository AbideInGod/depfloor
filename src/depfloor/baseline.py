"""Remember known findings, so that only new ones count."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from .check import Finding, Result
from .files import MAX_MANIFEST, read_source
from .metadata import ProjectError

Key = tuple[str, str, str, str, str]  # package, symbol, kind, reason and the file


def _place(path: Path, folder: Path) -> str:
    """As seen from the directory of the baseline, so that it works on every computer."""
    path, folder = path.resolve(), folder.resolve()
    return (
        path.relative_to(folder, walk_up=True) if path.anchor == folder.anchor else path
    ).as_posix()


def _key(finding: Finding, path: Path, folder: Path) -> Key:
    return finding.package, str(finding.symbol), finding.kind, finding.reason, _place(path, folder)


def save(file: Path, results: list[Result]) -> int:
    """Without lines, as those change all the time. Returns how many entries there are."""
    keys = {
        _key(finding, usage.path, file.parent)
        for result in results
        for finding in result.findings
        for usage in finding.usages
    }
    grouped: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
    for *group, path in sorted(keys):
        package, symbol, kind, reason = group
        grouped[package, symbol, kind, reason].append(path)
    entries = [
        {
            **{"package": package, "symbol": symbol, "kind": kind},
            **({"reason": reason} if reason else {}),
            "files": files,
        }
        for (package, symbol, kind, reason), files in grouped.items()
    ]
    content = json.dumps({"version": 1, "known": entries}, indent=2, ensure_ascii=False)
    try:
        file.write_text(content + "\n", encoding="utf-8", newline="\n")
    except OSError as exc:
        raise ProjectError(f"cannot write {file.name}: {exc.strerror or exc}") from exc
    return len(entries)


def load(file: Path) -> set[Key]:
    try:
        content = json.loads(read_source(file, MAX_MANIFEST))
        if content["version"] != 1:
            raise ProjectError(f"{file.name} is from another version of depfloor")
        return {
            (
                str(entry["package"]),
                str(entry["symbol"]),
                str(entry["kind"]),
                str(entry.get("reason", "")),
                str(path),
            )
            for entry in content["known"]
            for path in entry["files"]
        }
    except OSError as exc:
        raise ProjectError(f"cannot read the baseline {file.name}: {exc.strerror or exc}") from exc
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise ProjectError(f"{file.name} is not a baseline of depfloor") from exc


def hide_known(result: Result, known: set[Key], folder: Path) -> None:
    """Drop the uses that are known; a known problem in another file is new."""
    kept = []
    for finding in result.findings:
        usages = [u for u in finding.usages if _key(finding, u.path, folder) not in known]
        result.known += len(usages) < len(finding.usages)
        if usages:
            finding.usages = usages
            kept.append(finding)
    result.findings = kept
