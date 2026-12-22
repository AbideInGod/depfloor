"""Write results as one web page, which needs nothing from the internet."""

from __future__ import annotations

import html
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from . import __version__
from .check import Finding, Result
from .files import read_source
from .usage import Usage

MAX_PLACES = 20  # of one finding
MAX_WIDTH = 300
STYLE = """
:root{color-scheme:light dark;--bg:#f7f7f5;--card:#fff;--text:#1d1f21;--dim:#5f6670;--line:#dcdedf;
--bad:#b3261e;--warn:#8a5a00;--good:#1c7044;--code:#f0f1ef;--hit:#fde9e7}
@media (prefers-color-scheme:dark){:root{--bg:#17191b;--card:#202326;--text:#e8e9ea;--dim:#a2a9b1;
--line:#363a3f;--bad:#ff9d94;--warn:#f0c060;--good:#7fd6a4;--code:#17191b;--hit:#4a2522}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.5 system-ui,sans-serif}
main{max-width:60rem;margin:0 auto;padding:2rem 1rem 4rem}
h1{font-size:1.75rem;margin:0}h2{font-size:1.25rem;margin:2.5rem 0 .75rem}
h3{font-size:1rem;margin:0;overflow-wrap:anywhere}
p{margin:.25rem 0}.dim{color:var(--dim)}
.bad{color:var(--bad)}.warn{color:var(--warn)}.good{color:var(--good)}
article{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:1rem;
margin:.75rem 0;overflow-wrap:anywhere}
pre{background:var(--code);border-radius:6px;padding:.5rem 0;margin:.25rem 0 .75rem;overflow-x:auto;
font:13px/1.6 ui-monospace,monospace}
pre span{display:block;padding:0 .75rem;white-space:pre}pre .hit{background:var(--hit)}
pre i{display:inline-block;min-width:3em;color:var(--dim);font-style:normal;user-select:none}
.table{overflow-x:auto}table{border-collapse:collapse;width:100%;background:var(--card)}
th,td{text-align:left;padding:.5rem .75rem;border:1px solid var(--line)}
input{font:inherit;width:100%;padding:.5rem .75rem;border:1px solid var(--line);border-radius:6px;
background:var(--card);color:var(--text)}label{display:block;margin:1.5rem 0 .25rem}
input:focus-visible,summary:focus-visible{outline:2px solid var(--good);outline-offset:2px}
a{color:inherit}[hidden]{display:none}
"""
SCRIPT = """
const box=document.querySelector('input'),none=document.querySelector('#none');
box.addEventListener('input',()=>{let shown=0;const words=box.value.toLowerCase();
for(const card of document.querySelectorAll('article')){
card.hidden=!card.textContent.toLowerCase().includes(words);shown+=!card.hidden}
none.hidden=shown>0})
"""


@dataclass
class Part:
    """One project, with its result or the reason why it was not checked."""

    title: str
    result: Result | None
    error: str = ""


def _text(value: object) -> str:
    text = "".join(c if c.isprintable() else ascii(c)[1:-1] for c in str(value))
    return html.escape(text)


def _code(usage: Usage) -> str:
    """The line, with those around it."""
    if usage.cell:
        return ""
    try:
        lines = read_source(usage.path).decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    if usage.line > len(lines):
        return ""
    shown = []
    for number in range(max(1, usage.line - 2), min(len(lines), usage.line + 2) + 1):
        line = _text(lines[number - 1].expandtabs(4)[:MAX_WIDTH])
        kind = ' class="hit"' if number == usage.line else ""
        shown.append(f"<span{kind}><i>{number}</i> {line}</span>")
    return f"<pre>{''.join(shown)}</pre>"


def _card(kind: str, text: str, more: Iterable[str], usages: list[Usage], place: Any) -> str:
    parts = [f'<article><h3 class="{kind}">{_text(text)}</h3>']
    parts += [f"<p>{_linked(line)}</p>" for line in more]
    for usage in usages[:MAX_PLACES]:
        parts.append(f'<p class="dim">{_text(place(usage))}</p>{_code(usage)}')
    if len(usages) > MAX_PLACES:
        parts.append(f'<p class="dim">and {len(usages) - MAX_PLACES} more places</p>')
    return "".join([*parts, "</article>"])


def _linked(line: str) -> str:
    if line.startswith("https://github.com/") and " " not in line:
        return f'<a href="{_text(line)}" rel="noreferrer">{_text(line)}</a>'
    return _text(line)


def page(
    parts: list[Part],
    explain: Callable[[Finding], str],
    said: Callable[[Finding], list[str]],
    warned: Callable[[Result], list[tuple[str, list[Usage]]]],
    place: Callable[[Usage], str],
) -> str:
    results = [p.result for p in parts if p.result]
    count = sum(len(r.findings) for r in results)
    warnings = sum(len(warned(r)) for r in results)
    unread = sum(len(r.failed) + len(r.unparsed) for r in results) + sum(
        p.result is None for p in parts
    )
    is_open = unread > 0 or any(r.is_incomplete for r in results) or not parts
    said_ = "Nothing had to be compared" if not parts else "No problems found"
    if count:
        said_ = f"{count} problem{'s' * (count != 1)}"
    elif is_open and parts:
        said_ = "Not everything could be checked"
    kind = "bad" if count else "warn" if is_open else "good"
    summary = f'<p class="{kind}"><strong>{said_}</strong>'
    summary += f", {warnings} warning{'s' * (warnings != 1)}" if warnings else ""
    summary += f"; {unread} could not be checked" if unread else ""
    body = [f"<h1>depfloor report</h1>{summary}</p>"]
    if count + warnings > 5:
        body.append('<label for="find">Find a package, name or file</label><input id="find">')
        body.append('<p id="none" hidden>Nothing has this text.</p>')
    for part in parts:
        body.append(_project(part, explain, said, warned, place))
    body.append(f'<p class="dim">Made by depfloor {_text(__version__)}</p>')
    script = f"<script>{SCRIPT}</script>" if count + warnings > 5 else ""
    # Even if something got through, it could not load or send anything.
    policy = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'"
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{policy}">'
        '<meta name="viewport" content="width=device-width">'
        f"<title>depfloor report</title><style>{STYLE}</style></head>"
        f"<body><main>{''.join(body)}</main>{script}</body></html>\n"
    )


def _project(
    part: Part,
    explain: Callable[[Finding], str],
    said: Callable[[Finding], list[str]],
    warned: Callable[[Result], list[tuple[str, list[Usage]]]],
    place: Callable[[Usage], str],
) -> str:
    body = [f"<section><h2>{_text(part.title)}</h2>"]
    result = part.result
    if result is None:
        return f'{body[0]}<p class="bad">Not checked: {_text(part.error)}</p></section>'
    body += [_card("bad", explain(f), said(f), f.usages, place) for f in result.findings]
    body += [_card("warn", text, (), usages, place) for text, usages in warned(result)]
    if result.checked:
        first, last = ("In use", "Newer") if result.is_upgrade else ("Oldest", "Newest")
        body.append(
            f'<div class="table"><table><thead><tr><th>Dependency<th>{first}<th>{last}<th>Problems'
            "</tr></thead><tbody>"
        )
        for name, low, high in result.checked:
            gone = sum(f.package == name for f in result.findings)
            kind = "bad" if gone else "good"
            body.append(
                f"<tr><td>{_text(name)}<td>{_text(low)}<td>{_text(high)}"
                f'<td class="{kind}">{gone or "none"}</tr>'
            )
        body.append("</tbody></table></div>")
    unread = [(place(Usage(None, path, 1, 1)).partition(":")[0], r) for path, r in result.unparsed]
    for name, reason in (*result.failed, *unread):
        body.append(f'<p class="bad">Not checked: {_text(name)}: {_text(reason)}</p>')
    for name, reason in result.skipped:
        body.append(f'<p class="dim">Skipped {_text(name)}: {_text(reason)}</p>')
    if result.unsure:
        names = ", ".join(name for _, name in result.unsure)
        body.append(
            f"<details><summary>Not sure about {len(result.unsure)} of {result.names} names"
            f'</summary><p class="dim">{_text(names)}</p></details>'
        )
    body += [f'<p class="dim">{_text(note)}</p>' for note in (result.origin, *result.notes) if note]
    return "".join([*body, "</section>"])
