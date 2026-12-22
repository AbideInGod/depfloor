"""Render results for people, scripts and GitHub Actions."""

from __future__ import annotations

import html
import json
import re
import secrets
from dataclasses import asdict
from pathlib import Path
from typing import Any

from . import age, migrate, sarif, screen, security, snippet, web
from .check import Finding, Result, suggested_floors
from .diff import Diff
from .files import read_source
from .fix import Change
from .guards import guard
from .history import History
from .migrate import Migration
from .safest import Safe
from .suite import Run
from .usage import Usage


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def printable(line: str) -> str:
    """Names may come from anywhere: keep them from controlling a terminal or CI."""
    text = "".join(c if c.isprintable() else ascii(c)[1:-1] for c in line)
    # GitHub takes these for commands, the second even in the middle of a line.
    return re.sub(r"^(\s*):(?=:)", r"\1: ", text).replace("##[", "# #[")


def _some(versions: list[Any]) -> str:
    more = f" and {len(versions) - 3} more" if len(versions) > 3 else ""
    return ", ".join(map(str, versions[:3])) + more


def _explain(finding: Finding) -> str:
    if finding.kind == "undefined":
        text = f"{finding.symbol} is not one of the {finding.declared} of {finding.package}"
        return f"{text}; what it does depends on the interpreter; {finding.works} is similar"
    where = f"{finding.package} {finding.broken}"
    if finding.reason:
        text = f"{finding.symbol} cannot be called like this in {where}: {finding.reason}"
        text += (
            f"; you use {finding.works}" if finding.pinned else f"; `{finding.declared}` allows it"
        )
        if finding.boundary:
            return f"{text}; changed in {finding.boundary}"
        return text
    if finding.kind == "too-new":
        text = f"{finding.symbol} does not exist in {where}, which `{finding.declared}` allows"
        if finding.floor and not finding.boundary:
            return text + f"; added in {finding.floor} or earlier"
        return text + (f"; added in {finding.boundary}" if finding.boundary else "")
    if finding.kind == "gap":
        text = f"{finding.symbol} does not exist in {finding.package} {_some(finding.where)}"
        return f"{text}, which `{finding.declared}` allows; older and newer releases have it"
    if finding.kind == "passing":
        text = f"{finding.symbol} exists in {finding.package} {_some(finding.where)}, but neither"
        return f"{text} in the oldest nor in the newest release that `{finding.declared}` allows"
    text = f"{finding.symbol} no longer exists in {where}"
    if finding.pinned:
        text += f"; you use {finding.works}"
    else:
        text += f", which `{finding.declared}` allows"
    if finding.boundary:
        text += f"; removed in {finding.boundary}"
    return text + _instead(finding)


def _instead(finding: Finding) -> str:
    if not finding.instead:
        return ""
    if finding.instead.is_sure:
        return f"; use {finding.instead.text} instead"
    return f"; it has {finding.instead.text}, which may be what you need"


def _said(finding: Finding) -> list[str]:
    lines = []
    if finding.warned:
        lines.append(f'{finding.package} {finding.warned_in} says: "{finding.warned}"')
    note = finding.note
    if note is None:
        return lines
    return [
        *lines,
        *(f'{finding.package} {note.version} says: "{line}"' for line in note.lines),
        note.url,
    ]


def sarif_of(parts: list[web.Part], root: Path, name: str) -> str:
    def warned(result: Result) -> list[tuple[str, str, str, list[Usage]]]:
        kinds = ["deprecated"] * len(result.deprecated) + ["unlisted"] * len(result.unlisted)
        kinds += ["absent"] * len(result.absent)
        names = [f"{d.package} {d.symbol}" for d in result.deprecated]
        names += [u.name for u in result.unlisted]
        names += [f"{a.package} {a.symbol}" for a in result.absent]
        texts = _warned(result)
        return [(k, n, printable(t), u) for k, n, (t, u) in zip(kinds, names, texts, strict=True)]

    results = [part.result for part in parts if part.result]
    is_complete = len(results) == len(parts) and not any(r.is_incomplete for r in results)
    explain = lambda f: printable(_explain(f))  # noqa: E731
    content = sarif.build(results, root, explain, warned, printable(name), is_complete)
    return json.dumps(content, indent=2)


def web_page(parts: list[web.Part], root: Path) -> str:
    return web.page(parts, _explain, _said, _warned, lambda u: _place(u, root, column=False))


def _place(usage: Usage, root: Path, column: bool = True) -> str:
    cell = f"cell {usage.cell}, line " if usage.cell else ""
    end = f":{usage.column}" if column else ""
    return f"{_relative(usage.path, root)}:{cell}{usage.line}{end}"


def _warnings(result: Result, root: Path, verbose: bool) -> list[str]:
    lines = []
    for text, usages in _warned(result):
        lines.append(f"warning: {text}")
        shown = usages if verbose else usages[:3]
        lines += [f"    {_place(u, root)}" for u in shown]
        if len(shown) < len(usages):
            lines.append(f"    ... and {len(usages) - len(shown)} more")
        lines.append("")
    return lines


def _warned(result: Result) -> list[tuple[str, list[Usage]]]:
    """What works today, but may not for long."""
    found = []
    for old in result.deprecated:
        note = f": {old.note}" if old.note else ""
        text = f"{old.symbol} is deprecated in {old.package} {old.version}{note}"
        found.append((text, old.usages))
    for entry in result.unlisted:
        text = f"{entry.name} is imported, but not in the list of dependencies"
        if entry.via:
            text += f"; it is only there because {entry.via} needs it"
        found.append((text, entry.usages))
    for absent in result.absent:
        low, high = absent.versions
        where = f"{absent.package} {low}" + (f", nor in {high}" if low != high else "")
        found.append((f"{absent.symbol} does not exist in {where}", absent.usages))
    return found


def text(result: Result, root: Path, verbose: bool = False, guards: bool = False) -> str:
    lines = []
    for finding in result.findings:
        lines.append(_explain(finding))
        shown = finding.usages if verbose else finding.usages[:3]
        lines += [f"    {_place(u, root)}" for u in shown]
        if len(shown) < len(finding.usages):
            lines.append(f"    ... and {len(finding.usages) - len(shown)} more")
        lines += [f"    {line}" for line in _said(finding)]
        lines.append("")
        if guards and (code := guard(finding)):
            both = f"To keep the older versions of {finding.package}"
            if finding.kind == "removed":
                both = f"To allow both old and new versions of {finding.package}"
            lines += [f"    {both}:", "", *(f"        {c}".rstrip() for c in code.split("\n")), ""]
    lines += _warnings(result, root, verbose)
    floors = suggested_floors(result)
    if floors:
        lines.append("Raise these lower bounds, or guard the newer API:")
        for name, version in sorted(floors.items()):
            lines.append("    HAI 1.3" if name == "LOLCODE" else f"    {name}>={version}")
        lines.append("")
    if verbose:
        lines += [f"checked {name} {low} .. {high}" for name, low, high in result.checked]
        for name, versions in sorted(result.between.items()):
            if versions:
                lines.append(f"also checked {name} {', '.join(map(str, versions))}")
        lines += [f"not imported, or only with a guard: {name}" for name in result.unused]
    lines += [f"skipped {name}: {reason}" for name, reason in result.skipped]
    lines += [f"failed {name}: {reason}" for name, reason in result.failed]
    lines += [f"failed {_relative(p, root)}: {reason}" for p, reason in result.unparsed]
    if result.unsure:
        names = [name for _, name in result.unsure]
        listed = ", ".join(names if verbose else names[:3])
        more = "" if verbose or len(names) <= 3 else f" and {len(names) - 3} more"
        lines.append(f"not sure about {len(names)} of {result.names} names: {listed}{more}")
    if result.unused and not result.checked and not verbose:
        lines.append(f"not imported, or only with a guard: {', '.join(result.unused)}")
    if result.is_upgrade:
        lines.append(result.origin)
        for name, low, high in result.checked:
            if low == high:
                lines.append(f"{name} {low} is the newest already")
            else:
                gone = sum(f.package == name for f in result.findings)
                unsure = sum(package == name for package, _ in result.unsure)
                lines.append(f"{name} {low} -> {high}: {_problems(gone, unsure)}")
    lines += [f"note: {note}" for note in result.notes]
    count = len(result.findings)
    summary = "no problems found" if not count else f"{count} problem{'s' * (count != 1)} found"
    if result.known:
        summary = summary.replace("no problems", "no new problems") + f", {result.known} known"
    warned = len(result.deprecated) + len(result.unlisted) + len(result.absent)
    if warned:
        summary += f", {warned} warning{'s' * (warned != 1)}"
    checked = len(result.checked)
    lines.append(f"{summary}; {checked} dependenc{'y' if checked == 1 else 'ies'} checked")
    return "\n".join(map(printable, lines))


def _problems(count: int, unsure: int) -> str:
    if count:
        return f"{count} problem{'s' * (count != 1)}"
    return "no problems, but see above" if unsure else "all that you use is still there"


REGISTRIES = {
    "python": "PyPI",
    "javascript": "npm",
    "rust": "crates.io",
    "php": "Packagist",
    "java": "Maven Central",
}


def history(answer: History, language: str) -> str:
    name, package = answer.symbol, answer.package
    added = f"added in {answer.added} ({answer.before} does not have it)"
    removed = f"removed in {answer.removed} ({answer.last} still had it)"
    if not answer.exact:
        # Some releases between the two cannot be judged.
        added = f"added after {answer.before}, in {answer.added} or earlier"
        removed = f"removed after {answer.last}, in {answer.removed} or earlier"
    match answer.kind:
        case "added":
            text = f"{name} was {added}; {package} {answer.newest} has it"
        case "always":
            text = (
                f"{name} is in {package} since {answer.oldest} or earlier; {answer.newest} has it"
            )
        case "removed":
            text = f"{name} was {removed}; {package} {answer.newest} does not have it"
        case "brief":
            text = f"{name} was {added} and {removed}"
        case "never":
            text = f"{name} is neither in {package} {answer.oldest} nor in {answer.newest}"
        case _:
            text = f"cannot tell for sure whether {package} has {name}"
    return printable(f"{text} [{REGISTRIES.get(language, language)}]")


def history_as_json(answer: History, language: str) -> str:
    fields: dict[str, str | None] = {"language": language}
    fields |= {k: None if v is None else str(v) for k, v in vars(answer).items()}
    return json.dumps({**fields, "exact": answer.exact}, indent=2)


def fixed(changes: list[Change], left: list[str], root: Path) -> str:
    lines = [
        f"fixed {_relative(c.path, root)}:{c.line}: {c.name}: {c.before} -> {c.after}"
        for c in changes
    ]
    lines += [f"could not raise {name}: please edit it yourself" for name in left]
    if any(c.name != "HAI" for c in changes):
        lines.append("If you have a lock file, update it now.")
    return "\n".join(map(printable, [*lines, ""]))


def as_json(result: Result, root: Path) -> str:
    return json.dumps(as_dict(result, root), indent=2)


def _places(usages: list[Usage], root: Path) -> list[dict[str, Any]]:
    return [
        {"path": _relative(u.path, root), "line": u.line, "column": u.column}
        | ({"cell": u.cell} if u.cell else {})
        for u in usages
    ]


def as_dict(result: Result, root: Path) -> dict[str, Any]:
    return {
        **({"upgrade": True} if result.is_upgrade else {}),
        "findings": [
            {
                "package": f.package,
                "declared": f.declared,
                "symbol": str(f.symbol),
                "kind": f.kind,
                "reason": f.reason or None,
                "broken_version": str(f.broken),
                "working_version": str(f.works),
                "boundary_version": str(f.boundary) if f.boundary else None,
                "floor_version": str(f.floor) if f.floor else None,
                "pinned": f.pinned,
                "guard": guard(f) or None,
                "instead": f.instead.text if f.instead else None,
                "instead_is_sure": f.instead.is_sure if f.instead else None,
                "warning": f.warned or None,
                "release_notes": asdict(f.note) if f.note else None,
                "versions_between": [str(v) for v in f.where],
                "usages": _places(f.usages, root),
            }
            for f in result.findings
        ],
        "deprecated": [
            {
                "package": d.package,
                "version": str(d.version),
                "symbol": str(d.symbol),
                "note": d.note or None,
                "usages": _places(d.usages, root),
            }
            for d in result.deprecated
        ],
        "absent": [
            {"package": a.package, "symbol": str(a.symbol), "locations": _places(a.usages, root)}
            for a in result.absent
        ],
        "unlisted": [
            {"name": u.name, "comes_with": u.via or None, "usages": _places(u.usages, root)}
            for u in result.unlisted
        ],
        "suggested_floors": {n: str(v) for n, v in sorted(suggested_floors(result).items())},
        "checked": [
            {"package": n, "floor": str(low), "newest": str(high)}
            for n, low, high in result.checked
        ],
        "names": result.names,
        "unsure": [{"package": p, "symbol": s} for p, s in result.unsure],
        "not_imported": result.unused,
        "skipped": [{"name": n, "reason": r} for n, r in result.skipped],
        "failed": [{"name": n, "reason": r} for n, r in result.failed]
        + [{"name": _relative(p, root), "reason": r} for p, r in result.unparsed],
        "known": result.known,
        "notes": result.notes,
    }


def markdown_text(text: str) -> str:
    return _plain(text)


MARK = "<!-- depfloor -->"  # tells the action which comment is its own


def comment(parts: list[web.Part], root: Path, base: str) -> str:
    """Markdown for a pull request, or nothing if it changes no dependency."""
    lines: list[str] = []
    count = unsure = 0
    is_open = any(part.result is None or part.result.is_incomplete for part in parts)
    for part in parts:
        result = part.result
        if result is None:
            lines += [f"Not checked: {_plain(part.title)}: {_plain(part.error)}", ""]
            continue
        rows = [entry for entry in result.checked if entry[1] != entry[2]]
        if not rows and not result.is_incomplete and not result.skipped:
            continue
        count += len(result.findings)
        unsure += len(result.unsure)
        if len(parts) > 1:
            lines += [f"#### {_plain(part.title)}", ""]
        if rows:
            lines += ["| Dependency | From | To | Your code |", "| --- | --- | --- | --- |"]
        for name, low, high in rows[:MAX_ROWS]:
            gone = sum(f.package == name for f in result.findings)
            open_ = sum(package == name for package, _ in result.unsure)
            state = f"❌ {_problems(gone, open_)}" if gone else "✅ all that it uses is still there"
            if open_ and not gone:
                state = f"⚠️ not sure about {open_} name{'s' * (open_ != 1)}"
            lines.append(f"| {_cell(name)} | {_cell(str(low))} | {_cell(str(high))} | {state} |")
        lines.append("")
        for finding in result.findings[:MAX_ROWS]:
            lines.append(f"- {_plain(_explain(finding))}")
            shown = [_code(_place(u, root, column=False)) for u in finding.usages[:5]]
            more = f" and {len(finding.usages) - 5} more" if len(finding.usages) > 5 else ""
            lines.append(f"  - in {', '.join(shown)}{more}")
            lines += [f"  - {_plain(line)}" for line in _said(finding)]
        if len(result.findings) > MAX_ROWS:
            lines.append(f"- and {len(result.findings) - MAX_ROWS} more")
        for name, reason in (*result.failed, *result.skipped):
            lines.append(f"- Not checked: {_plain(name)}: {_plain(reason)}")
        for path, reason in result.unparsed:
            lines.append(f"- Not checked: {_plain(_relative(path, root))}: {_plain(reason)}")
        lines += [f"- Note: {_plain(note)}" for note in result.notes]
        lines.append("")
    if not lines:
        return ""
    title = "nothing that your code uses is gone"
    if count:
        title = f"this breaks {count} thing{'s' * (count != 1)} that your code uses"
    elif is_open:
        title = "not everything could be checked"
    elif unsure:
        title = "nothing that your code uses is surely gone"
    head = [MARK, f"### depfloor: {title}", ""]
    base = base[:12] if re.fullmatch("[0-9a-f]{40,}", base) else base
    end = f"<sub>Compared with {_plain(base)}. Changed behaviour is not found, so tests are still "
    end += "needed. Made by [depfloor](https://github.com/AbideInGod/depfloor).</sub>"
    text = "\n".join([*head, *lines, end])
    return text if len(text) < MAX_COMMENT else "\n".join([*head, "The list is too long.", "", end])


def _escape(value: str, prop: bool = False) -> str:
    value = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return value.replace(":", "%3A").replace(",", "%2C") if prop else value


MAX_ROWS = 50
MAX_COMMENT = 60_000  # GitHub takes 65,536 characters


def _plain(text: str) -> str:
    """Names may come from anywhere, so they must not become links, images or cells."""
    text = html.escape(printable(text), quote=False)
    text = re.sub(r"([\\`*_\[\]|~@#])", r"\\\1", text)
    return text.replace("://", ":&#47;&#47;").replace("www.", "www&#46;")


def _cell(text: str) -> str:
    return _code(text).replace("|", "\\|")


def summary(result: Result, root: Path, title: str = "") -> str:
    """Markdown, for the page of a workflow run on GitHub."""
    lines = [f"### depfloor{': ' * bool(title)}{_plain(title)}", ""]
    if result.findings:
        lines += ["| Package | Allowed | Problem | Where |", "| --- | --- | --- | --- |"]
        for f in result.findings[:MAX_ROWS]:
            first = f.usages[0]
            more = f" and {len(f.usages) - 1} more" if len(f.usages) > 1 else ""
            place = _cell(_place(first, root, column=False)) + more
            cells = (_cell(f.package), _cell(f.declared), _plain(_explain(f)), place)
            lines.append(f"| {' | '.join(cells)} |")
        if len(result.findings) > MAX_ROWS:
            lines += ["", f"And {len(result.findings) - MAX_ROWS} more."]
        lines.append("")
    floors = suggested_floors(result)
    if floors:
        raised = ", ".join(_code(f"{n}>={v}") for n, v in sorted(floors.items()))
        lines += [f"To fix it, run `depfloor --fix`, which allows {raised}.", ""]
    warned = _warned(result)
    lines += [f"- Warning: {_plain(text)}" for text, _ in warned[:MAX_ROWS]]
    lines += [""] * bool(warned)
    unread = [(_relative(path, root), reason) for path, reason in result.unparsed]
    for name, reason in (*result.failed, *unread, *result.skipped):
        lines.append(f"- Not checked: {_plain(name)}: {_plain(reason)}")
    if result.unsure:
        lines.append(f"- Not sure about {len(result.unsure)} of {result.names} names")
    count = len(result.findings)
    said = f"{count} problem{'s' * (count != 1)} found" if count else "No problems found"
    if result.failed or unread or (result.skipped and not result.checked):
        said += ", but **not everything could be checked**"
    known = f", {result.known} known" if result.known else ""
    checked = len(result.checked)
    lines += ["", f"{said}{known}; {checked} dependenc{'y' if checked == 1 else 'ies'} checked."]
    return "\n".join([*lines, ""])


def _annotation(kind: str, usage: Usage, text: str, root: Path) -> str:
    place = f"line={usage.line},col={usage.column}"
    if usage.cell:  # Its lines are not those of the file.
        place = "line=1"
        text += f" (cell {usage.cell}, line {usage.line})"
    file = _escape(_relative(usage.path, root), True)
    return f"::{kind} file={file},{place},title=depfloor::{_escape(text)}"


def github(result: Result, root: Path) -> str:
    lines = [_annotation("error", u, _explain(f), root) for f in result.findings for u in f.usages]
    for text_, usages in _warned(result):
        lines += [_annotation("warning", u, text_, root) for u in usages]
    token = secrets.token_hex(16)  # Nothing in the text can be taken for a command.
    return "\n".join([*lines, f"::stop-commands::{token}", text(result, root), f"::{token}::"])


# -- comparing two versions ------------------------------------------------

MAX_LISTED = 40
OPEN = "The package makes some of its names while it runs, and those are not compared."
PASSED_ON = "The crate passes on all names of another one, and those are not compared."
PARTS = (
    ("removed", "Removed"),
    ("changed", "Changed, so that calls that worked fail"),
    ("defaults", "Other default values"),
    ("added", "Added"),
    ("extended", "Can be called in more ways"),
)
NOT_COMPARED = {
    "javascript": "Parameters are not compared in JavaScript, and neither are types.",
    "rust": "Parameters, fields and what traits require are not compared in Rust.",
}


def _advice(found: Diff) -> str:
    if found.is_empty and not found.breaks:
        if found.is_own and found.language == "javascript":
            return "Too little could be compared. Build the package first, so that its files exist."
        return "Too little could be compared to tell."
    what = {
        "major": "This breaks code that uses it",
        "minor": "This only adds things",
        "patch": "Nothing that others use was found to be different",
    }[found.level]
    if not found.next:
        return f"{what}."
    if not found.is_own:
        if found.breaks and not found.is_announced:
            return f"{what}, although by semantic versioning only {found.next} should."
        return f"{what}."
    if found.is_announced:
        return f"{what}. The version {found.version} says so already."
    has = f"; the project says {found.version}" if found.version else ""
    if not found.version:
        has = "; depfloor could not find out which one the project has"
    return f"{what}. By semantic versioning, the next version is {found.next}{has}."


def _title(found: Diff) -> str:
    registry = REGISTRIES.get(found.language, found.language)
    return f"{found.package}: {found.old} compared with {found.new} [{registry}]"


def diff(found: Diff, verbose: bool = False) -> str:
    lines = [_title(found)]
    for key, title in PARTS:
        changes = getattr(found, key)
        if not changes:
            continue
        lines += ["", f"{title} ({len(changes)}):"]
        shown = changes if verbose else changes[:MAX_LISTED]
        lines += [f"  {c.name}{f': {c.detail}' if c.detail else ''}" for c in shown]
        if len(changes) > len(shown):
            lines.append(f"  and {len(changes) - len(shown)} more; -v shows them")
    lines += ["", _advice(found)]
    if found.language in NOT_COMPARED:
        lines.append(NOT_COMPARED[found.language])
    if found.is_open:
        lines.append(PASSED_ON if found.language == "rust" else OPEN)
    if found.unsure:
        lines.append(f"{len(found.unsure)} of {found.names} names could not be judged for sure.")
        if verbose:
            lines += [f"  {name}" for name in found.unsure]
    return "\n".join(map(printable, lines))


def _code(text: str) -> str:
    """As code in Markdown, whatever it has in it."""
    return "`" + printable(text).replace("`", "'") + "`"


def diff_as_markdown(found: Diff) -> str:
    lines = [f"### {_plain(_title(found))}", "", _advice(found)]
    for key, title in PARTS:
        changes = getattr(found, key)
        if not changes:
            continue
        lines += ["", f"<details open><summary>{title} ({len(changes)})</summary>", ""]
        for change in changes[:500]:
            detail = f": {_plain(change.detail)}" if change.detail else ""
            lines.append(f"- {_code(change.name)}{detail}")
        if len(changes) > 500:
            lines.append(f"- and {len(changes) - 500} more")
        lines += ["", "</details>"]
    if found.language in NOT_COMPARED:
        lines += ["", NOT_COMPARED[found.language]]
    if found.is_open:
        lines += ["", PASSED_ON if found.language == "rust" else OPEN]
    if found.unsure:
        lines += ["", f"{len(found.unsure)} of {found.names} names could not be judged for sure."]
    return "\n".join(lines)


def diff_as_json(found: Diff) -> str:
    too_little = found.is_empty and not found.breaks
    content = {
        "package": found.package,
        "language": found.language,
        "old": found.old,
        "new": found.version if found.is_own else found.new,
        "breaks": found.breaks,
        # Never let a comparison of nothing look like a pass.
        "level": None if too_little else found.level,
        "next_version": None if too_little else found.next or None,
        "names": found.names,
        "complete": not found.is_open and not too_little,
        **{key: [asdict(c) for c in getattr(found, key)] for key, _ in PARTS},
        "unsure": found.unsure,
    }
    return json.dumps(content, indent=2)


def _first_places(usages: list[Usage], root: Path) -> str:
    more = f" and {len(usages) - 1} more" if len(usages) > 1 else ""
    return f"{_place(usages[0], root, column=False)}{more}"


def safe_versions(result: Result, answers: list[Safe], root: Path) -> str:
    lines = []
    for answer in answers:
        name = answer.package
        if answer.current == answer.newest:
            lines.append(f"{name} {answer.current}: is the newest already")
            continue
        change = f"{name} {answer.current} -> {answer.version}"
        if answer.broken is None:
            unsure = f"not sure about {answer.unsure} name{'s' * (answer.unsure != 1)}"
            end = unsure if answer.unsure else "has all that you use"
            lines.append(f"{change}: the newest; {end}")
            continue
        if answer.version == answer.current:
            change = f"{name} {answer.current}: stay"
        else:
            change += ": as far as you can go"
        lines.append(f"{change}; {answer.broken} breaks this:")
        for finding in answer.findings:
            extra = _instead(finding)
            lines.append(f"    {finding.symbol} ({_first_places(finding.usages, root)}){extra}")
    lines += [f"skipped {name}: {reason}" for name, reason in result.skipped]
    lines += [f"failed {name}: {reason}" for name, reason in result.failed]
    lines += [f"failed {_relative(p, root)}: {reason}" for p, reason in result.unparsed]
    lines += [f"note: {note}" for note in result.notes]
    lines.append(f"{result.origin}. This finds what is gone, not what behaves differently.")
    return "\n".join(map(printable, lines))


def safe_as_json(result: Result, answers: list[Safe], root: Path) -> str:
    versions = [
        {
            "package": a.package,
            "current": str(a.current),
            "safe": str(a.version),
            "newest": str(a.newest),
            "breaks_at": str(a.broken) if a.broken else None,
            "unsure": a.unsure,
        }
        for a in answers
    ]
    return json.dumps({"versions": versions, **as_dict(result, root)}, indent=2)


def holes(result: Result, found: security.Report, root: Path) -> str:
    lines = []
    for entry in found.unsafe:
        count = len(entry.holes)
        lines.append(
            f"{entry.package} {entry.version} has {count} known security hole{'s' * (count != 1)}:"
        )
        for hole in entry.holes:
            severity = f" ({hole.severity})" if hole.severity else ""
            lines.append(f"    {hole.name}{severity}: {hole.summary}")
        lines += [f"    {line}" for line in _way_out(entry, root)]
        lines.append("")
    lines += [f"not looked at {name}: {reason}" for name, reason in found.unknown]
    lines += [f"failed {_relative(p, root)}: {reason}" for p, reason in result.unparsed]
    lines += [f"note: {note}" for note in result.notes]
    unsafe, total = len(found.unsafe), len(found.unsafe) + len(found.fine)
    said = f"{unsafe} of {total}" if unsafe else f"none of {total}"
    lines.append(
        f"{said} dependenc{'y' if total == 1 else 'ies'} with known security holes, by osv.dev; "
        f"{result.origin}. What dependencies need themselves is not looked at."
    )
    return "\n".join(map(printable, lines))


def _way_out(entry: security.Unsafe, root: Path) -> list[str]:
    if entry.fixed is not None:
        end = " and has all that your code uses" if entry.is_checked else ""
        end = "; no code imports it" if entry.is_unused else end
        return [f"=> {entry.fixed} has none of them{end}"]
    if entry.needed is None:
        return ["=> no release without a known hole was found"]
    lines = [f"=> {entry.needed} has none of them, but lacks what your code uses:"]
    return lines + [
        f"   {symbol} ({_first_places(places, root)})" for symbol, places in entry.lacks
    ]


def holes_as_json(result: Result, found: security.Report, root: Path) -> str:
    content = {
        "unsafe": [
            {
                "package": e.package,
                "version": str(e.version),
                "holes": [
                    {
                        "id": h.name,
                        "aliases": sorted(h.aliases - {h.name}),
                        "severity": h.severity or None,
                        "summary": h.summary,
                        "url": h.url,
                    }
                    for h in e.holes
                ],
                "fixed_version": str(e.fixed) if e.fixed else None,
                "checked_with_code": e.is_checked,
                "breaking_version": str(e.needed) if e.needed and not e.fixed else None,
                "breaks": [
                    {"symbol": str(s), "usages": _places(places, root)}
                    for s, places in (e.lacks if not e.fixed else [])
                ],
            }
            for e in found.unsafe
        ],
        "fine": [{"package": n, "version": str(v)} for n, v in found.fine],
        "not_looked_at": [{"name": n, "reason": r} for n, r in found.unknown],
        "failed": [{"name": _relative(p, root), "reason": r} for p, r in result.unparsed],
        "notes": result.notes,
    }
    return json.dumps(content, indent=2)


def ages(found: age.Report) -> str:
    months = f"{found.months} month{'s' * (found.months != 1)}"
    lines = [f"rule: what you require has been out for at least {months}, so since {found.since}"]
    count = 0
    for entry in found.entries:
        text = f"{entry.package} {entry.declared}"
        if entry.is_too_new:
            count += 1
            rest = f"{_minor(entry.floor)} came out on {entry.released}"
            if entry.newest is None:
                rest += ", and there is no older one that would do"
            else:
                rest += f"; the rule allows {_minor(entry.newest)} ({entry.newest_date}) or older"
            lines.append(f"{text}: too new; {rest}")
        else:
            lines.append(f"{text}: fine; you may require up to {_minor(entry.newest)}")
    lines += [f"skipped {name}: {reason}" for name, reason in found.skipped]
    lines += [f"failed {name}: {reason}" for name, reason in found.failed]
    checked = len(found.entries)
    lines.append(
        f"{count or 'none'} of {checked} dependenc{'y' if checked == 1 else 'ies'} too new"
    )
    return "\n".join(map(printable, lines))


def _minor(version: Any) -> str:
    return ".".join(map(str, version.release[:2]))


def ages_as_json(found: age.Report) -> str:
    content = {
        "months": found.months,
        "since": str(found.since),
        "dependencies": [
            {
                "package": e.package,
                "declared": e.declared,
                "floor": str(e.floor),
                "released": str(e.released),
                "too_new": e.is_too_new,
                "allowed": str(e.newest) if e.newest else None,
                "allowed_released": str(e.newest_date) if e.newest_date else None,
            }
            for e in found.entries
        ],
        "skipped": [{"name": n, "reason": r} for n, r in found.skipped],
        "failed": [{"name": n, "reason": r} for n, r in found.failed],
    }
    return json.dumps(content, indent=2)


def migration(found: Migration, root: Path, is_written: bool) -> str:
    lines = migrate.diff(found, root).splitlines()
    lines += [""] * bool(lines)
    for done in found.done:
        newer = done.finding.boundary or done.finding.broken
        when = f"needs {done.finding.package} {newer} or newer"
        when = "works with both versions" if done.works_before else when
        place = _place(done.usage, root, column=False)
        lines.append(f"{place}: {done.finding.symbol} -> {done.text}; {when}")
    for left in found.left:
        place = _place(left.usage, root, column=False)
        lines.append(f"by hand {place}: {left.finding.symbol}: {left.reason}{_maybe(left)}")
        if left.finding.warned:
            lines += [f"    {line}" for line in _said(left.finding)]
    if found.unsure:
        shown = ", ".join(found.unsure[:5])
        more = f" and {len(found.unsure) - 5} more" if len(found.unsure) > 5 else ""
        lines.append(f"not sure whether these are still there, so look at them: {shown}{more}")
    count = len(found.files)
    files = f"{count} file{'s' * (count != 1)}"
    if not found.done:
        lines.append("nothing that can be changed for sure")
    elif is_written:
        lines.append(f"changed {files}; run your tests, and look at the changes before you commit")
    else:
        lines.append(f"this would change {files}; add --write to do it")
    return "\n".join(map(printable, lines))


def _maybe(left: migrate.Left) -> str:
    instead = left.finding.instead
    return "" if instead is None or instead.is_sure else f"; maybe {instead.text}"


def migration_as_json(found: Migration, root: Path, is_written: bool) -> str:
    def entry(finding: Finding, usage: Usage) -> dict[str, Any]:
        return {
            "package": finding.package,
            "symbol": str(finding.symbol),
            **_places([usage], root)[0],
        }

    content = {
        "written": is_written,
        "diff": migrate.diff(found, root),
        "done": [
            {**entry(d.finding, d.usage), "instead": d.text, "works_before": d.works_before}
            for d in found.done
        ],
        "unsure": found.unsure,
        "by_hand": [{**entry(e.finding, e.usage), "reason": e.reason} for e in found.left],
    }
    return json.dumps(content, indent=2)


def view(result: Result, root: Path, title: str) -> screen.View:
    """What to show on the whole screen."""

    def places(usages: list[Usage]) -> list[str]:
        lines = []
        for usage in usages[:20]:
            lines += [_place(usage, root, column=False), *_around(usage), ""]
        return lines

    items = []
    for finding in result.findings:
        details = [*_said(finding), *([""] if _said(finding) else []), *places(finding.usages)]
        items.append(screen.Item(_explain(finding), "problem", details))
    items += [screen.Item(text, "warning", places(usages)) for text, usages in _warned(result)]
    unread = [(_relative(path, root), reason) for path, reason in result.unparsed]
    for name, reason in (*result.failed, *unread, *result.skipped):
        items.append(screen.Item(f"not checked: {name}: {reason}", "note"))
    for package, name in result.unsure:
        items.append(screen.Item(f"not sure: {name} in {package}", "note"))
    for name, low, high in result.checked:
        items.append(screen.Item(f"checked {name} {low} .. {high}", "note"))
    for item in items:
        item.title = printable(item.title)
        item.details = [printable(line) for line in item.details]
    count = len(result.findings)
    said = f"{count} problem{'s' * (count != 1)}" if count else "no problems found"
    return screen.View(printable(f"depfloor: {title}: {said}"), items)


def _around(usage: Usage) -> list[str]:
    """The lines of code around it."""
    if usage.cell:
        return []
    try:
        lines = read_source(usage.path).decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    numbers = range(max(1, usage.line - 2), min(len(lines), usage.line + 2) + 1)
    return [
        f"  {'>' if n == usage.line else ' '} {n:4} {lines[n - 1].expandtabs(4)}" for n in numbers
    ]


def snippets(found: snippet.Report) -> str:
    lines = [f"line {p.line}: {p.text}" for p in found.unknown]
    for problem in found.problems:
        similar = f"; did you mean {problem.similar}?" if problem.similar else ""
        lines.append(f"line {problem.line}: {problem.text}{similar}")
    lines += [f"warning: {text}" for text in found.warnings]
    lines += [f"failed {name}: {reason}" for name, reason in found.failed]
    if found.unsure:
        shown = ", ".join(found.unsure[:5])
        more = f" and {len(found.unsure) - 5} more" if len(found.unsure) > 5 else ""
        lines.append(f"not sure about {shown}{more}")
    if found.packages:
        named = ", ".join(f"{p.package} {p.version}" for p in found.packages)
        lines.append(f"looked at {named}")
    count = len(found.problems)
    said = f"{count} problem{'s' * (count != 1)} found" if count else "no made-up names found"
    if found.unknown and not count:
        said = "not everything could be checked"
    if found.is_empty:
        said = "nothing to check: found no import of a package"
    lines.append(f"{said}; {found.names} name{'s' * (found.names != 1)} checked")
    return "\n".join(map(printable, lines))


def snippets_as_json(found: snippet.Report) -> str:
    content = {
        "language": found.language,
        "problems": [{**asdict(p), "similar": p.similar or None} for p in found.problems],
        "unknown_packages": [asdict(p) for p in found.unknown],
        "warnings": found.warnings,
        "unsure": found.unsure,
        "failed": [{"name": n, "reason": r} for n, r in found.failed],
        "packages": [
            {
                "import": p.imported,
                "package": p.package,
                "version": p.version,
                "first_release": str(p.first) if p.first else None,
            }
            for p in found.packages
        ],
        "names": found.names,
        "complete": found.is_complete,
    }
    return json.dumps(content, indent=2)


def runs(found: list[Run]) -> str:
    lines = [
        f"{run.outcome}: {run.title}{f' ({run.detail})' if run.detail else ''}" for run in found
    ]
    failed = {run.title.rpartition(", ")[2]: run for run in found if run.outcome == "failed"}
    if "oldest versions" in failed:
        used = ", ".join(failed["oldest versions"].versions[:30])
        lines += [
            f"The oldest versions were: {used}",
            "`depfloor` without `test` may tell which of them lack something that the code uses.",
        ]
    return "\n".join(map(printable, lines))
