"""Build the website of depfloor.

    python site/build.py OUTPUT --wheel dist/depfloor-....whl   build it, without the network
    python site/build.py --update-data [PACKAGE ...]            look at the releases again

Everything on the pages about packages comes from site/data/releases.json, which the second
command writes. It asks depfloor itself about each name, and downloads a lot.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import quote

from packaging.utils import (
    InvalidSdistFilename,
    InvalidWheelFilename,
    parse_sdist_filename,
    parse_wheel_filename,
)
from packaging.version import Version

SITE = Path(__file__).resolve().parent
README = SITE.parent / "README.md"
STATIC = SITE / "static"
DATA = SITE / "data"
RELEASES = DATA / "releases.json"
NAMES = DATA / "names.json"
PYTHONS = [f"3.{minor}.99" for minor in range(7, 15)]


# Data about packages


def first_with(state: Callable[[int], str], series: list[int]) -> int | None:
    """The position of the release that added a name, if it and the one before are certain.

    ``series`` has the last release of each minor version. All of them are looked at, as a
    name can be removed and added again; then there is no answer.
    """
    known = [(position, state(position)) for position in series]
    with_it = [position for position, found in known if found == "exists"]
    without = [position for position, found in known if found == "missing"]
    if not with_it or not without or without[-1] > with_it[0] or with_it[-1] != series[-1]:
        return None
    low, high = without[-1], with_it[0]
    while high - low > 1:
        middle = (low + high) // 2
        found = state(middle)
        if found == "missing":
            low = middle
        elif found == "exists":
            high = middle
        else:
            return None
    return high


def stable_versions(package: str) -> set[Version]:
    """Also those that are withdrawn, or that no Python version here can install."""
    from depfloor.index import DEFAULT_INDEX, INDEX_HEADERS, MAX_INDEX, get

    body, _, _ = get(f"{DEFAULT_INDEX}{package}/", MAX_INDEX, INDEX_HEADERS)
    found = set()
    for file in json.loads(body)["files"]:
        name = file["filename"]
        with suppress(InvalidWheelFilename, InvalidSdistFilename):
            is_wheel = name.endswith(".whl")
            found.add(parse_wheel_filename(name)[1] if is_wheel else parse_sdist_filename(name)[1])
    return {version for version in found if not version.is_prerelease}


def look_up(ecosystem: str, package: str, names: list[str]) -> dict[str, Any]:
    from depfloor.api import ArchiveError, Symbol, read_sdist, read_wheel
    from depfloor.index import Index, PackageIndexError
    from depfloor.javascript.package import JsSymbol
    from depfloor.javascript.registry import Registry

    load: Callable[[Any], Any]
    symbols: dict[str, Any] = {}
    others: set[Any]
    if ecosystem == "python":
        index = Index()
        archives = index.releases(package, PYTHONS)
        versions = [v for v in archives if not v.is_prerelease]
        others = stable_versions(package) - set(versions)
        module = package.replace("-", "_")
        for name in names:
            path, _, keyword = name.removesuffix("=)").partition("(")
            symbols[name] = Symbol((module,), tuple(path.split(".")), keyword or None)

        def load(version: Any) -> Any:
            archive = archives[version]
            data = index.fetch(archive)
            return read_wheel(data) if archive.is_wheel else read_sdist(data, archive.filename)

    else:
        registry = Registry()
        others = set()
        tarballs, latest = registry.releases(package)
        versions = [v for v in tarballs if "-" not in str(v) and (latest is None or v <= latest)]
        symbols = {name: JsSymbol(package, name) for name in names}

        def load(version: Any) -> Any:
            return registry.package(tarballs[version])

    states: dict[int, dict[str, str]] = {}

    def state(position: int, name: str) -> str:
        if position not in states:
            try:
                found = load(versions[position])
                states[position] = {n: found.state(s).name.lower() for n, s in symbols.items()}
            except (ArchiveError, PackageIndexError) as exc:
                print(f"  {package} {versions[position]}: {exc}")
                states[position] = dict.fromkeys(symbols, "unknown")
        return states[position][name]

    # The last release of each minor version.
    series = sorted({tuple(v.release[:2]): i for i, v in enumerate(versions)}.values())
    answers = []
    for name in names:
        position = first_with(lambda i, name=name: state(i, name), series)
        if position and any(versions[position - 1] < v < versions[position] for v in others):
            position = None  # A withdrawn release may have been the first with it.
        print(f"  {name}: {versions[position] if position else 'not certain'}", flush=True)
        if position:
            answers.append(
                {
                    "name": name,
                    "first_with": str(versions[position]),
                    "last_without": str(versions[position - 1]),
                }
            )
    return {
        "ecosystem": ecosystem,
        "package": package,
        "oldest": str(versions[0]),
        "newest": str(versions[-1]),
        "looked_at": len(states),
        "date": datetime.now(UTC).date().isoformat(),
        "answers": answers,
    }


def update_data(only: list[str]) -> None:
    known = json.loads(RELEASES.read_text("utf-8")) if RELEASES.exists() else {}
    wanted = json.loads(NAMES.read_text("utf-8"))
    current = {f"{ecosystem}/{package}" for ecosystem in wanted for package in wanted[ecosystem]}
    known = {key: entry for key, entry in known.items() if key in current}
    for ecosystem, packages in wanted.items():
        for package, names in packages.items():
            if only and package not in only:
                continue
            print(f"{ecosystem} {package}", flush=True)
            known[f"{ecosystem}/{package}"] = look_up(ecosystem, package, names)
            text = json.dumps(dict(sorted(known.items())), indent=1, ensure_ascii=False)
            RELEASES.write_text(text + "\n", "utf-8", newline="\n")


# Pages

BASE = "https://abideingod.github.io/depfloor/"
GITHUB = "https://github.com/AbideInGod/depfloor"
MIN_ANSWERS = 3  # for a page about a package
STRICT = "default-src 'none'; style-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'"
# Pyodide compiles WebAssembly. Its worker comes from a blob: URL, so that this binds it, too.
PLAYGROUND = STRICT + (
    "; script-src 'self' blob: 'wasm-unsafe-eval'; worker-src blob:; connect-src 'self'"
    " https://cdn.jsdelivr.net/pyodide/ https://pypi.org/simple/"
    " https://files.pythonhosted.org/ https://registry.npmjs.org/"
    " https://proxy.golang.org/ https://sum.golang.org/ https://api.nuget.org/"
)
# The images in the README are on other hosts.
WITH_IMAGES = STRICT.replace("img-src 'self'", "img-src 'self' https://img.shields.io")

# Path, title, description, and what it takes from the README: the name of a section, or
# "section/summary" for something that can be unfolded there. "?" stands before a section
# that may not be there yet; a page without any content is left out.
GUIDE: list[tuple[str, str, str, list[str]]] = [
    ("quick-start", "Quick start", "Run depfloor on your project, read a finding and fix it.",
     ["quick-start", "example", "what-it-checks", "why"]),
    ("upgrades", "Upgrades and single names",
     "See what an upgrade would break, and when a package got a name.", ["?upgrade", "?when"]),
    ("safe-versions", "Safe versions",
     "Find versions that break nothing, and fix security holes without breaking your code.",
     ["?safe"]),
    ("pull-requests", "Pull requests",
     "Get a comment that says what a new version breaks, and in which lines.",
     ["?pull-requests"]),
    ("ai-code", "Check AI-written code",
     "Find packages and functions that an AI made up.", ["?snippet"]),
    ("reports", "Watch, view and reports",
     "Check while you work, and show the results on the screen, as a web page or on GitHub.",
     ["?views"]),
    ("warnings", "Warnings",
     "Names that are deprecated, and packages that you import but do not list.", ["?warnings"]),
    ("compare", "Compare versions",
     "List everything that changed between two versions, or since your last release.", ["?diff"]),
    ("tests", "Oldest and newest versions",
     "Run your tests with the oldest and the newest versions that you allow.", ["?test"]),
    ("python", "Python", "What depfloor checks in Python projects, and which guards it knows.",
     ["=python", "configuration/Source paths, guards and exceptions"]),
    ("javascript", "JavaScript and TypeScript",
     "Check what you import from npm packages at both ends of each range.", ["javascript"]),
    ("php", "PHP", "Check what you use from Composer packages.", ["php"]),
    ("ruby", "Ruby", "Check what you use from gems.", ["ruby"]),
    ("rust", "Rust", "Check the paths that you use from crates.", ["rust"]),
    ("dart", "Dart and Flutter", "Check what you use from pub.dev packages.", ["dart"]),
    ("go-java-csharp", "Go, Java and C#",
     "Check whether the newest release still has what you use.", ["upgrades"]),
    ("more-languages", "Swift, C, C++, R and others",
     "Scala, Clojure, Elixir, Erlang, Julia, Lua and Bash, too: what is read and checked.",
     ["more"]),
    ("github-action", "GitHub Action", "Show findings on pull requests.",
     ["configuration/Set up GitHub Actions", "configuration/Show a badge"]),
    ("pre-commit", "pre-commit", "Run depfloor before each commit.",
     ["configuration/Set up pre-commit"]),
    ("coding-agents", "Coding agents", "Let a coding agent check the APIs it uses.", ["ai"]),
    ("settings", "Settings", "Options, exit codes, source paths, guards and exceptions.",
     ["configuration/CLI options and exit codes",
      "?configuration/Start with a large project: only new problems",
      "configuration/Source paths, guards and exceptions"]),
    ("accuracy", "Accuracy and limits",
     "How depfloor was measured, what it misses, and why a clean scan is no guarantee.",
     ["accuracy"]),
]  # fmt: skip
OWN_TEXT = {
    "python": """
<p>In a directory with a <code>pyproject.toml</code>, <code>setup.cfg</code>,
<code>setup.py</code>, or only a <code>requirements.txt</code>, <code>Pipfile</code>,
<code>environment.yml</code> or <code>pixi.toml</code>, depfloor checks the modules,
names, class members and keyword arguments that you use from your dependencies.
It also follows objects whose class it can tell, such as
<code>client = httpx.Client()</code>.</p>
<pre><code>[project]
name = "example"
version = "1.0"
dependencies = ["anyio&gt;=3"]</code></pre>
<p>If the code uses <code>anyio.Path</code>, this range is too wide:</p>
<pre><code>anyio.Path does not exist in anyio 3.0.0, which `&gt;=3` allows; added in 3.3.0
</code></pre>
<p>It reads the releases that the Python versions in <code>requires-python</code> can install.
Compiled modules hide many names. depfloor then says that it is not sure.</p>
""",
}


def sections(readme: str) -> dict[str, str]:
    """The README by the names of its anchors, with the headings."""
    parts = re.split(r'<a name="([\w-]+)"></a>\s*(?=<h2>)', readme)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def from_readme(found: dict[str, str], wanted: str) -> str:
    """Raises ``KeyError`` if the README no longer has it."""
    optional = wanted.startswith("?")
    name, _, summary = wanted.removeprefix("?").partition("/")
    if wanted.startswith("="):
        return OWN_TEXT[wanted[1:]]
    if optional and name not in found:
        return ""
    content = found[name]
    if not summary:
        return content
    for title, inside in re.findall(
        r"<details>\s*<summary>(.*?)</summary>(.*?)</details>", content, re.DOTALL
    ):
        if re.sub(r"<[^>]*>", "", title).strip() == summary:
            return f"<h2>{escape(summary)}</h2>{inside}"
    if optional:
        return ""
    raise KeyError(wanted)


def linked(content: str) -> str:
    """Links inside the README lead to the page that has the section."""

    def replace(match: re.Match[str]) -> str:
        for path, _, _, wanted in GUIDE:
            if any(w.lstrip("?").partition("/")[0] == match[1] for w in wanted):
                return f'href="../{path}/"'
        return f'href="{GITHUB}#{match[1]}"'

    content = re.sub(r'href="#([\w-]+)"', replace, content)
    content = re.sub(r' style="text-align: right;"', "", content)
    return content.replace("<table>", '<div class="scroll"><table>').replace(
        "</table>", "</table></div>"
    )


class Site:
    def __init__(self, output: Path) -> None:
        self.output = output
        self.addresses: list[tuple[str, str | None]] = []

    def page(
        self,
        path: str,
        title: str,
        description: str,
        body: str,
        *,
        policy: str = STRICT,
        scripts: str = "",
        date: str | None = None,
    ) -> None:
        """``path`` is empty, or ends with a slash."""
        is_missing = path == "404.html"
        up = BASE if is_missing else "../" * path.count("/")
        if is_missing:  # It is shown at any depth, also in a local copy of the site.
            up = "/depfloor/"
        address = BASE + path
        here = [("Guide", "guide/quick-start/", "guide/"), ("When was it added?", "when/", "when/")]
        menu = "".join(
            f'<a href="{up}{to}"{" aria-current=true" if path.startswith(area) else ""}>{name}</a>'
            for name, to, area in here
        )
        known = (
            '<meta name="robots" content="noindex">'
            if is_missing
            else f"""<link rel="canonical" href="{address}">
<meta property="og:title" content="{escape(title)}">
<meta property="og:description" content="{escape(description)}">
<meta property="og:url" content="{address}">
<meta property="og:type" content="website">"""
        )
        html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>{escape(title)}</title>
<meta name="description" content="{escape(description)}">
{known}
<link rel="icon" type="image/svg+xml" href="{up}static/favicon.svg">
<link rel="stylesheet" href="{up}static/style.css">
</head>
<body>
<a class="skip" href="#main">Skip to the content</a>
<header class="top slab"><a class="home" href="{up or "./"}">depfloor</a>{menu}
<a href="{GITHUB}">GitHub</a></header>
<main id="main">
{body}
</main>
<footer class="band"><p>depfloor is free software under the MIT License. This site has no
trackers and no cookies. <a href="{GITHUB}/issues">Report a mistake</a></p></footer>
{scripts}</body>
</html>
"""
        file = self.output / path if is_missing else self.output / path / "index.html"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(html, "utf-8", newline="\n")
        if not is_missing:
            self.addresses.append((address, date))

    def sitemap(self) -> None:
        lines = [
            f"<url><loc>{escape(address)}</loc>"
            + (f"<lastmod>{date}</lastmod>" if date else "")
            + "</url>"
            for address, date in self.addresses
        ]
        content = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "\n".join(lines)
            + "\n</urlset>\n"
        )
        (self.output / "sitemap.xml").write_text(content, "utf-8", newline="\n")


def guide(site: Site, readme: str) -> list[tuple[str, str, str]]:
    found = sections(readme)
    pages = []
    for path, title, description, wanted in GUIDE:
        content = "".join(from_readme(found, w) for w in wanted)
        if "/" not in wanted[0]:  # The page has a heading of its own.
            content = re.sub(r"^<h2>.*?</h2>", "", content)
        if content:
            pages.append((path, title, description, content))
    for path, title, description, content in pages:
        menu = "".join(
            f'<li><a href="../{to}/"{" aria-current=page" if to == path else ""}>{name}</a></li>'
            for to, name, _, _ in pages
        )
        policy = WITH_IMAGES if "https://img.shields.io" in content else STRICT
        body = f"""<div class="band"><div class="text">
<nav aria-label="Guide"><ul>{menu}</ul></nav>
<article><h1>{title}</h1>{linked(content)}</article></div></div>"""
        site.page(f"guide/{path}/", f"{title} - depfloor guide", description, body, policy=policy)
    return [(path, title, description) for path, title, description, _ in pages]


def drawing(without: str, having: str) -> str:
    return (
        f'<div class="range"><div class="no">{escape(without)}<small>does not have it</small></div>'
        f"<div>{escape(having)}<small>has it</small></div></div>"
    )


def slug(name: str) -> str:
    return re.sub(r"\W+", "-", name).strip("-")


def release_url(ecosystem: str, package: str, version: str) -> str:
    if ecosystem == "python":
        return f"https://pypi.org/project/{quote(package)}/{quote(version)}/"
    return f"https://www.npmjs.com/package/{quote(package, safe='@/')}/v/{quote(version)}"


def full_name(ecosystem: str, package: str, name: str) -> str:
    return f"{package.replace('-', '_')}.{name}" if ecosystem == "python" else name


METHOD = """<p>depfloor compared the published files of the releases, without running them.
Pre-releases are left out, and there is no answer if a withdrawn release lies between the two. It
looked at the last release of
each minor version, and at those around the change. Releases are in the order of their versions,
not of their dates.</p>"""


def when(site: Site, data: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Pages that say in which release each name appeared."""
    pages = []
    for entry in data.values():
        if len(entry["answers"]) < MIN_ANSWERS:
            continue
        ecosystem, package = entry["ecosystem"], entry["package"]
        path = f"when/{ecosystem}/{package.replace('@', '').replace('/', '-')}/"
        pages.append((path, entry))
        shop = "PyPI" if ecosystem == "python" else "npm"
        rows = []
        for answer in entry["answers"]:
            name, first, last = (answer[k] for k in ("name", "first_with", "last_without"))
            shown = full_name(ecosystem, package, name)
            url = escape(release_url(ecosystem, package, first))
            rows.append(
                f'<tr><td><a href="{slug(name)}/"><code>{escape(shown)}</code></a></td>'
                f'<td><a href="{url}">{escape(first)}</a></td><td>{escape(last)}</td></tr>'
            )
            answer_page(site, path, entry, answer, shop)
        names = ", ".join(a["name"] for a in entry["answers"][:4])
        body = f"""<div class="band"><h1>When was it added to {escape(package)}?</h1>
<p class="lead"><span>The first {shop} release with each name, and the one before it, which does not
have it. Read from the releases up to {escape(entry["newest"])} on {entry["date"]}.</span></p></div>
<div class="band"><div class="scroll"><table><thead><tr><th>Name</th><th>Added in</th>
<th>Not in</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>{METHOD}</div>"""
        site.page(
            path,
            f"When was it added to {package}? {len(rows)} names",
            f"The first release of {package} with {names} and other names, read from the releases.",
            body,
            date=entry["date"],
        )
    items = "".join(
        f'<li><a href="{path.removeprefix("when/")}">{escape(entry["package"])}'
        f"<small>{'Python' if entry['ecosystem'] == 'python' else 'npm'},"
        f" {len(entry['answers'])} names</small></a></li>"
        for path, entry in pages
    )
    body = f"""<div class="band"><h1>In which version was it added?</h1>
<p class="lead"><span>Pick a package to see the first release that has a name. depfloor read these
from the releases themselves. Where it was not certain, there is no answer.</span></p></div>
<div class="band"><ul class="links">{items}</ul></div>"""
    title = "In which version was it added? Python and npm packages"
    site.page("when/", title, "The first release with a name, for popular packages.", body)
    return pages


def answer_page(
    site: Site,
    above: str,
    entry: dict[str, Any],
    answer: dict[str, str],
    shop: str,
) -> None:
    ecosystem, package = entry["ecosystem"], entry["package"]
    name, first, last = (answer[k] for k in ("name", "first_with", "last_without"))
    shown = escape(full_name(ecosystem, package, name))
    packed, first_, last_ = escape(package), escape(first), escape(last)
    is_plain = re.fullmatch(r"\w+", name)
    if ecosystem == "python":
        declare = f"dependencies = [&quot;{packed}&gt;={first_}&quot;]"
        manifest = "pyproject.toml"
        module = package.replace("-", "_")
        guard = f"""<h2>To support older versions, too</h2>
<pre><code>try:
    from {module} import {name}
except ImportError:
    ...  # what to do with older versions</code></pre>"""
    else:
        declare = f"&quot;dependencies&quot;: {{ &quot;{packed}&quot;: &quot;^{first_}&quot; }}"
        manifest = "package.json"
        guard = ""
    if not is_plain:
        guard = ""
        use = shown
    elif ecosystem == "python":
        use = f"from {package.replace('-', '_')} import {name}"
    else:
        use = f"import {{ {name} }} from &quot;{packed}&quot;"
    attempt = f"{ecosystem if ecosystem == 'python' else 'javascript'}:{package}:{name}:{last}"
    attempt_link = (
        f'<p><a href="../../../../#try={escape(attempt)}">Check a project that allows {last_}'
        " in the playground</a></p>"
        if is_plain
        else ""
    )
    others = "".join(
        f'<li><a href="../{slug(a["name"])}/">{escape(a["name"])}</a></li>'
        for a in entry["answers"]
        if a["name"] != name
    )
    body = f"""<div class="band slab"><h1>In which version was {shown} added to {packed}?</h1>
<p class="lead"><span>In <a href="{escape(release_url(ecosystem, package, first))}">{packed}
{first_}</a>. The release before it on {shop},
<a href="{escape(release_url(ecosystem, package, last))}">{last_}</a>, does not have it.</span></p>
{drawing(last, first)}
<p>This is about <code>{use}</code>. Other modules of {packed} may have had it before.</p></div>
<div class="band"><div class="pair"><div><h2>If your code needs it</h2>
<p>Do not allow older versions in <code>{manifest}</code>:</p>
<pre><code>{declare}</code></pre>{attempt_link}</div>
<div>{guard or "<h2>How we know</h2>" + METHOD}</div>
</div></div>
<div class="band"><h2>Other names in {packed}</h2><ul class="links">{others}</ul>
<p><a href="../">All of them in one table</a></p>{METHOD if guard else ""}</div>"""
    site.page(
        f"{above}{slug(name)}/",
        f"In which version was {full_name(ecosystem, package, name)} added to {package}?",
        f"{full_name(ecosystem, package, name)} was added to {package} in version {first}."
        f" Version {last} does not have it.",
        body,
        date=entry["date"],
    )


def home(site: Site, wheel: str, guides: list[tuple[str, str, str]], pages: list[Any]) -> None:
    choices = "".join(
        f'<label class="pick"><input type="radio" name="language" value="{value}"'
        f"{' checked' if value == 'python' else ''}><span>{name}</span></label>"
        for value, name in (
            ("python", "Python"),
            ("javascript", "JavaScript, TypeScript"),
            ("go", "Go"),
            ("csharp", "C#"),
        )
    )
    guide_links = "".join(
        f'<li><a href="guide/{path}/">{title}<small>{description}</small></a></li>'
        for path, title, description in guides
    )
    packages = "".join(
        f'<li><a href="{path}">{escape(entry["package"])}</a></li>' for path, entry in pages
    )
    body = f"""<div class="band slab">
<h1>Does your code work with the oldest versions it allows?</h1>
<p class="lead"><span>depfloor reads the oldest and the newest release that your dependency ranges
allow, and lists the names you use that one of them does not have.</span></p></div>
<div class="band">
<noscript><p>The playground needs JavaScript. The command below does not.</p></noscript>
<form id="play" class="play" data-wheel="{escape(wheel)}" hidden>
<fieldset><legend>Try it on your code</legend>{choices}</fieldset>
<div class="files">
<div><label for="code" id="code-label">Your code</label>
<textarea id="code" spellcheck="false" autocapitalize="off" autocomplete="off"></textarea></div>
<div><label for="manifest" id="manifest-label">Your dependencies</label>
<textarea id="manifest" spellcheck="false" autocapitalize="off" autocomplete="off"
aria-describedby="hint"></textarea><p class="hint" id="hint"></p></div>
</div>
<div class="run"><button id="check">Check</button>
<button id="stop" class="plain" type="button" hidden>Stop</button>
<p id="status" role="status"></p></div>
<div id="result"></div>
<p class="hint">Your code stays in this browser: depfloor itself runs here. To get the releases, the
browser asks PyPI, npm, NuGet, or Go's proxy and checksum database for the packages that you
declare, so those see the names and versions of the packages, and your IP address. The first check
also downloads Python for the browser from jsDelivr, up to 13 MB. Large
packages can take a minute.</p>
</form></div>
<div class="band slab"><div class="pair"><div><h2>Check a whole project</h2>
<p>With <a href="https://docs.astral.sh/uv/">uv</a>, in the directory of your project:</p>
<pre><code>uvx depfloor</code></pre><p>Or install it with Python 3.12 or newer:</p>
<pre><code>pip install depfloor</code></pre></div>
<div><h2>What it finds</h2><p>Your tests run with new releases. Someone with an older one, which
your range allows, gets an import error.</p>
{drawing("anyio 3.0.0", "anyio 3.3.0")}
<p>This is <code>anyio.Path</code> with the range <code>anyio&gt;=3</code>. depfloor never installs,
imports or runs your project or its dependencies. A clean result
<a href="guide/accuracy/">is not a guarantee</a>.</p></div></div></div>
<div class="band"><h2>Languages and guide</h2>
<p>Python, JavaScript, TypeScript, PHP, Ruby, Rust, Dart, Go, Java, Kotlin, C#,
Swift, C, C++, Scala, Clojure, Elixir, Erlang, R, Julia, Lua and Bash. The
playground has Python, JavaScript, TypeScript, Go and C#; the others work on your computer.</p>
<ul class="links">{guide_links}</ul></div>
<div class="band"><h2>In which version was it added?</h2>
<p>The first release with a name, for some popular packages:</p>
<ul class="links">{packages}</ul></div>"""
    site.page(
        "",
        "depfloor: check your code against the oldest dependency versions it allows",
        "Find the APIs that your dependency versions lack, in Python, JavaScript, TypeScript,"
        " PHP, Ruby, Rust, Go, Java, C#, Swift, C++, R and others."
        " Try it in the browser, without installing anything.",
        body,
        policy=PLAYGROUND,
        scripts='<script src="static/play.js"></script>\n',
    )


def build(output: Path, wheel: Path) -> int:
    if output.exists() and any(output.iterdir()) and not (output / "sitemap.xml").exists():
        raise SystemExit(f"{output} has other files in it")
    shutil.rmtree(output, ignore_errors=True)
    shutil.copytree(STATIC, output / "static")
    shutil.copy(wheel, output / "static" / wheel.name)
    site = Site(output)
    guides = guide(site, README.read_text("utf-8"))
    pages = when(site, json.loads(RELEASES.read_text("utf-8")))
    home(site, f"static/{wheel.name}", guides, pages)
    lost = '<div class="band"><h1>There is no such page</h1><p><a href="/depfloor/">Go to the start'
    site.page("404.html", "No such page - depfloor", "Not found", lost + "</a></p></div>")
    site.sitemap()
    return len(site.addresses)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("arguments", nargs="*", metavar="OUTPUT or PACKAGE")
    parser.add_argument("--wheel", type=Path)
    parser.add_argument("--update-data", action="store_true")
    args = parser.parse_args(argv)
    if args.update_data:
        update_data(args.arguments)
    elif len(args.arguments) == 1 and args.wheel:
        print(f"{build(Path(args.arguments[0]), args.wheel)} pages", file=sys.stderr)
    else:
        parser.error("give an output directory and --wheel, or --update-data")


if __name__ == "__main__":
    main()
