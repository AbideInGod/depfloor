"""Write the files that set up depfloor on GitHub."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from . import __version__
from .diff import OWN
from .metadata import ProjectError

WORKFLOW = """\
# Written by `depfloor init`. See https://github.com/AbideInGod/depfloor
name: depfloor
on:
  pull_request:
  push:
    branches: [{branch}]
  schedule:
    - cron: "17 6 * * 1" # Mondays: new releases may have removed something
  workflow_dispatch:

permissions:
  contents: read

jobs:
  check:
    runs-on: ubuntu-latest{rights}
    steps:
      - uses: actions/checkout@v7
      - uses: AbideInGod/depfloor@v{version}{check}
"""
UPGRADE = """
  # Tells what would break with the newest versions, even those that you do not allow yet.
  upgrade:
    if: github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: AbideInGod/depfloor@v{version}
        with:
          upgrade: true{path}
"""
COMMENT = """
  # Tells in a comment what the new versions in a pull request, such as Dependabot's, break.
  comment:
    if: github.event_name == 'pull_request'
    runs-on: ubuntu-latest
    permissions:
      contents: read
      pull-requests: write
    steps:
      - uses: actions/checkout@v7
      - uses: AbideInGod/depfloor@v{version}
        with:
          comment: true{path}
"""
DIFF = """
  # Compares the library with its last release: is the version number high enough?
  diff:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: AbideInGod/depfloor@v{version}
        with:
          diff: true{path}
"""
TESTS = """
  # Runs the tests with the oldest and the newest versions that the project allows.
  tests:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951 # v10.4.2
      - run: uvx --python ">=3.12" depfloor@{version} test --path "$FOLDER"
        env:
          FOLDER: {path}
"""
ECOSYSTEMS = {
    "python": "pip", "javascript": "npm", "php": "composer", "rust": "cargo", "go": "gomod",
    "java": "maven", "csharp": "nuget", "ruby": "bundler", "dart": "pub",
    "elixir": "mix", "swift": "swift", "julia": "julia",
}  # fmt: skip
UPDATE = """\
  - package-ecosystem: {ecosystem}
    directory: {folder}
    schedule:
      interval: weekly
    groups:
      small-updates:
        update-types: [minor, patch]
"""


def write(
    root: Path,
    projects: list[tuple[str, str]],
    tests: bool,
    diff: bool,
    updates: bool,
    comment: bool = False,
    security_tab: bool = False,
) -> Iterator[tuple[Path, bool]]:
    """Write each file that is not there yet; tells for each whether it is new."""
    folder = root / ".github"
    if not (root / ".git").exists():
        raise ProjectError(f"{root} is not the top directory of a git repository")
    text = _workflow(root, projects, tests, diff, comment, security_tab)
    yield _write(root, folder / "workflows" / "depfloor.yml", text)
    if updates:
        other = folder / "dependabot.yaml"
        if other.exists():
            yield other, False
        else:
            yield _write(root, folder / "dependabot.yml", _dependabot(root, projects))


def _write(root: Path, file: Path, text: str) -> tuple[Path, bool]:
    if not file.parent.resolve().is_relative_to(root.resolve()):
        raise ProjectError(f"{file.parent} leads out of the project")
    file.parent.mkdir(parents=True, exist_ok=True)
    try:
        with file.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except FileExistsError:
        return file, False
    except OSError as exc:
        raise ProjectError(f"cannot write {file}: {exc}") from exc
    return file, True


def _quoted(text: str) -> str:
    if "${{" in text or not text.isprintable():  # GitHub would run what is in there.
        raise ProjectError(f"cannot write the name of this directory in a workflow: {text!r}")
    return "'" + text.replace("'", "''") + "'"


def _workflow(
    root: Path,
    projects: list[tuple[str, str]],
    tests: bool,
    diff: bool,
    comment: bool,
    security_tab: bool,
) -> str:
    several = len(projects) > 1 or projects[0][0] != "."
    given = "\n          all: true" if several else ""
    given += "\n          security-tab: true" if security_tab else ""
    text = WORKFLOW.format(
        version=__version__,
        branch=_quoted(_branch(root)),
        check=f"\n        with:{given}" if given else "",
        rights="\n    permissions:\n      contents: read\n      security-events: write"
        if security_tab
        else "",
    )
    text += UPGRADE.format(version=__version__, path="\n          all: true" if several else "")
    if comment:
        text += COMMENT.format(version=__version__, path="\n          all: true" if several else "")
    if diff:
        folder, _ = _only(projects, OWN, "--diff")
        path = "" if folder == "." else f"\n          path: {_quoted(folder)}"
        text += DIFF.format(version=__version__, path=path)
    if tests:
        folder, _ = _only(projects, ("python",), "--tests")
        text += TESTS.format(version=__version__, path=_quoted(folder))
    return text


def _only(
    projects: list[tuple[str, str]], languages: tuple[str, ...], option: str
) -> tuple[str, str]:
    """The first project that this works for."""
    found = next((p for p in projects if p[1] in languages), None)
    if found is None:
        raise ProjectError(f"{option} is for projects in {', '.join(languages)}")
    return found


def _branch(root: Path) -> str:
    """The branch that is checked out, which is the main one for most people."""
    try:
        head = (root / ".git" / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return "main"
    name = head.removeprefix("ref: refs/heads/")
    return name if name in ("main", "master", "develop", "trunk") else "main"


def _dependabot(root: Path, projects: list[tuple[str, str]]) -> str:
    text = "# Written by `depfloor init`.\nversion: 2\nupdates:\n"
    entries = []
    for folder, language in projects:
        ecosystem = ECOSYSTEMS.get(language, "")
        if not ecosystem:
            continue  # Dependabot does not know it.
        if ecosystem == "pip" and (root / folder / "uv.lock").is_file():
            ecosystem = "uv"
        if ecosystem == "maven" and not (root / folder / "pom.xml").is_file():
            ecosystem = "gradle"
        place = "/" if folder == "." else f"/{folder}"
        entries.append(UPDATE.format(ecosystem=ecosystem, folder=_quoted(place)))
    entries.append(UPDATE.format(ecosystem="github-actions", folder="/"))
    return text + "".join(dict.fromkeys(entries))
