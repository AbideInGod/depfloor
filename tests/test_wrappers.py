"""The npm package, the VS Code extension and the Homebrew formula."""

from __future__ import annotations

import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

import pytest

from depfloor import __version__, report
from depfloor.check import Deprecated, Finding, Result
from depfloor.unlisted import Unlisted
from depfloor.usage import Usage

ROOT = Path(__file__).parent.parent
EXTENSION = ROOT / "editors" / "vscode"
NPM = ROOT / "npm"
FORMULA = ROOT / "packaging" / "homebrew" / "depfloor.rb"
# VS Code's own program runs scripts, too: set DEPFLOOR_NODE to its path.
NODE = os.environ.get("DEPFLOOR_NODE") or shutil.which("node")
PROGRAM = shutil.which("depfloor", path=str(Path(sys.executable).parent))
CAT = "HAI 1.2\nI HAS A KITTEH ITZ A BUKKIT\nKTHXBYE\n"

pytestmark = pytest.mark.skipif(not EXTENSION.is_dir(), reason="not in the source archive")
needs_node = pytest.mark.skipif(not NODE, reason="needs Node.js")
needs_both = pytest.mark.skipif(not NODE or not PROGRAM, reason="needs Node.js and depfloor")


def node(*args: str | Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(NODE), *map(str, args)],
        env={**os.environ, "ELECTRON_RUN_AS_NODE": "1", **env},
        capture_output=True,
        encoding="utf-8",
        timeout=120,
    )


def numbers(version: str) -> list[int]:
    return [int(n) for n in version.split(".")]


def test_versions() -> None:
    used = json.loads((NPM / "package.json").read_text(encoding="utf-8"))["version"]
    script = (EXTENSION / "depfloor.js").read_text(encoding="utf-8")
    assert f'TOOL_VERSION = "{used}"' in script
    assert numbers(used) <= numbers(__version__)
    text = FORMULA.read_text(encoding="utf-8")
    assert re.search(r"/depfloor-([\d.]+)\.tar\.gz", text)


def test_nothing_runs_when_installed() -> None:
    for folder in (NPM, EXTENSION):
        about = json.loads((folder / "package.json").read_text(encoding="utf-8"))
        assert not about.keys() & {"scripts", "dependencies", "devDependencies"}


def test_a_project_cannot_choose_the_program() -> None:
    about = json.loads((EXTENSION / "package.json").read_text(encoding="utf-8"))
    settings = about["contributes"]["configuration"]["properties"]
    assert {settings[f"depfloor.{name}"]["scope"] for name in ("path", "uvxPath")} == {"machine"}
    assert about["capabilities"]["untrustedWorkspaces"]["supported"] is False


def finding(kind: str, **more: Any) -> Finding:
    values: dict[str, Any] = {
        "package": "lib",
        "declared": ">=1",
        "symbol": "lib.name",
        "broken": "1.0",
        "works": "2.0",
        "boundary": "1.5",
        "usages": [Usage(more.pop("symbol", "lib.name"), ROOT / more.pop("file", "app.py"), 1, 1)],
    }
    return Finding(kind=kind, **{**values, **more})


@needs_node
def test_explains_like_the_report() -> None:
    findings = [
        finding("too-new"),
        finding("too-new", boundary=None),
        finding("removed"),
        finding("removed", boundary=None),
        finding("removed", pinned=True, declared="v1", file="main.go"),
        finding("gap", where=["1.1", "1.2"]),
        finding("gap", where=["1.1", "1.2", "1.3", "1.4", "1.5"]),
        finding("passing", where=["1.1"]),
        finding("undefined", declared="20 colours"),
    ]
    if "reason" in Finding.__dataclass_fields__:
        findings += [
            finding("too-new", reason="it takes 1 argument"),
            finding("removed", reason="gone", pinned=True, boundary=None, file="A.java"),
        ]
    script = (
        "const t = require(process.argv[1]); const r = t.readReport(process.argv[2]);"
        "console.log(JSON.stringify(r.findings.map(t.explain)))"
    )
    data = report.as_json(Result(findings=findings), ROOT)
    done = node("-e", script, EXTENSION / "depfloor.js", data)
    assert done.stderr == ""
    assert json.loads(done.stdout) == [report._explain(f) for f in findings]


@needs_node
def test_never_a_program_of_the_project(tmp_path: Path) -> None:
    name = "uvx.exe" if os.name == "nt" else "uvx"
    program = tmp_path / name
    program.write_text("")
    program.chmod(0o755)
    script = (
        "const t = require(process.argv[1]); process.chdir(process.argv[2]);"
        "const f = (p) => t.findProgram('uvx', { PATH: p }, []) ?? null;"
        "console.log(JSON.stringify(['', '.', process.argv[2]].map(f)))"
    )
    done = node("-e", script, EXTENSION / "depfloor.js", tmp_path)
    assert json.loads(done.stdout) == [None, None, str(program)]


def extension(folder: Path, settings: dict[str, Any], *steps: str) -> dict[str, Any]:
    done = node(EXTENSION / "test" / "run.js", folder, json.dumps(settings), *steps)
    assert done.stderr == ""
    seen: dict[str, Any] = json.loads(done.stdout)
    return seen


@needs_both
def test_extension_shows_findings(tmp_path: Path) -> None:
    (tmp_path / "cat.lol").write_text(CAT)
    seen = extension(tmp_path, {"path": PROGRAM})
    [problem] = seen["problems"]["cat.lol"]
    assert problem["range"] == {"line": 1, "column": 15}
    assert problem["message"].startswith("BUKKIT does not exist in LOLCODE 1.2")
    assert (problem["source"], problem["code"]) == ("depfloor", "too-new")
    assert "1 problem found" in seen["status"]
    assert seen["messages"] == []
    about = json.loads((EXTENSION / "package.json").read_text(encoding="utf-8"))
    offered = {c["command"] for c in about["contributes"]["commands"]}
    assert set(seen["commands"]) == offered | {"depfloor.copy"}  # which only the light bulb uses


@needs_both
def test_extension_raises_only_after_a_yes(tmp_path: Path) -> None:
    cat = tmp_path / "cat.lol"
    cat.write_text(CAT)
    settings = {"path": PROGRAM, "run": "manual"}
    seen = extension(tmp_path, settings, "depfloor.fix")
    assert cat.read_text() == CAT
    assert "LOLCODE 1.3 or newer" in seen["messages"][0]["detail"]
    seen = extension(tmp_path, {**settings, "answer": "Raise"}, "depfloor.fix")
    assert cat.read_text() == CAT.replace("1.2", "1.3")
    assert seen["problems"] == {}
    assert "raised 1 lower bound." in seen["messages"][-1]["text"]


@needs_both
def test_extension_offers_fixes(tmp_path: Path) -> None:
    (tmp_path / "cat.lol").write_text(CAT)
    settings = {"path": PROGRAM, "answer": "Raise"}
    seen = extension(tmp_path, settings, "settle", "actions:cat.lol", "do:Raise")
    assert [a["title"] for a in seen["actions"]] == ["Raise the lower bound"]
    assert (tmp_path / "cat.lol").read_text() == CAT.replace("1.2", "1.3")


@needs_node
def test_extension_says_the_same_warnings(tmp_path: Path) -> None:
    result = Result(
        deprecated=[
            Deprecated("lib", "2.0", "lib.old", "use new", []),
            Deprecated("lib", "2.0", "lib.older", "", []),
        ],
        unlisted=[Unlisted("yaml", "", []), Unlisted("inner", "lib", [])],
    )
    script = (
        "const t = require(process.argv[1]); const r = t.readReport(process.argv[2]);"
        "console.log(JSON.stringify(t.warnings(r).map((w) => w.text)))"
    )
    done = node("-e", script, EXTENSION / "depfloor.js", report.as_json(result, ROOT))
    assert json.loads(done.stdout) == [text for text, _ in report._warned(result)]


@needs_node
def test_ignoring_a_line_never_breaks_it() -> None:
    lines = ["x = 1", "x = \\", 'x("""a', "x(`a"]
    script = (
        "const t = require(process.argv[1]); const lines = JSON.parse(process.argv[2]);"
        "const all = ['a.py', 'a.ts', 'a.vue'].map((f) => lines.map((l) => t.ignoreComment(f, l)));"
        "console.log(JSON.stringify(all))"
    )
    done = node("-e", script, EXTENSION / "depfloor.js", json.dumps(lines))
    nothing = [None] * 3
    assert json.loads(done.stdout) == [
        ["  # depfloor: ignore", *nothing],
        [" // depfloor: ignore", *nothing],
        [None, *nothing],
    ]


@needs_node
def test_the_extension_knows_the_languages_read_as_text(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "CMakeLists.txt").write_text("project(a)")
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "CMakeLists.txt").write_text("find_package(fmt 8.0)")
    script = (
        "const t = require(process.argv[1]); const [a, b] = process.argv.slice(2);"
        "const names = ['a.swift', 'a.cpp', 'a.ex', 'a.lua', 'a.clj', 'a.erl', 'a.R'];"
        "const comments = names.map((f) => t.ignoreComment(f, 'a'));"
        "const open = names.map((f) => t.ignoreComment(f, 'a = \\x22b'));"
        "console.log(JSON.stringify([t.hasProject(a), t.hasProject(b), comments, open]))"
    )
    done = node("-e", script, EXTENSION / "depfloor.js", str(tmp_path / "a"), str(tmp_path / "b"))
    marks = ["//", "//", "#", "--", ";", "%", "#"]
    expected = [False, True, [f"  {m} depfloor: ignore" for m in marks], [None] * 7]
    assert json.loads(done.stdout) == expected


@needs_both
def test_extension_checks_once_after_saves(tmp_path: Path) -> None:
    (tmp_path / "cat.lol").write_text(CAT)
    steps = ["settle", *["save:cat.lol"] * 3, "save:notes.txt", "wait:1700"]
    assert extension(tmp_path, {"path": PROGRAM}, *steps)["runs"] == 2
    manual = extension(tmp_path, {"path": PROGRAM, "run": "manual"}, *steps)
    assert manual["runs"] == 0


@needs_both
def test_extension_does_not_call_a_failure_a_pass(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text("{")
    (tmp_path / "index.js").write_text("")
    seen = extension(tmp_path, {"path": PROGRAM}, "depfloor.check")
    assert seen["status"].startswith("$(error)")
    assert seen["messages"][-1]["kind"] == "error"
    # Only the user's own settings choose a program, and only by its full path.
    seen = extension(tmp_path, {"path": "depfloor"})
    assert "not the full path" in seen["status"]


@needs_node
def test_extension_without_a_project(tmp_path: Path) -> None:
    seen = extension(tmp_path, {})
    assert (seen["runs"], seen["messages"], "status" in seen) == (0, [], False)


@needs_node
def test_npm_without_uv(tmp_path: Path) -> None:
    done = node(NPM / "bin" / "depfloor.js", PATH=str(tmp_path))
    assert done.returncode == 2
    assert "Install uv" in done.stderr


@needs_node
@pytest.mark.skipif(os.name == "nt", reason="uses scripts as programs")
@pytest.mark.parametrize("name", ["uvx", "pipx"])
def test_npm_passes_everything_on(tmp_path: Path, name: str) -> None:
    program = tmp_path / name
    program.write_text(f'#!{sys.executable}\nimport sys\nprint("|".join(sys.argv[1:]))\nexit(7)\n')
    program.chmod(0o755)
    done = node(NPM / "bin" / "depfloor.js", "--fix", "a b", "$(x)", PATH=str(tmp_path))
    assert done.returncode == 7
    assert done.stdout.strip().endswith("|--fix|a b|$(x)")
    version = json.loads((NPM / "package.json").read_text(encoding="utf-8"))["version"]
    assert re.search(rf"depfloor(@|==){re.escape(version)}\|", done.stdout)


def test_vsix(tmp_path: Path) -> None:
    build = runpy.run_path(str(EXTENSION / "package.py"))["build"]
    with zipfile.ZipFile(build(tmp_path)) as archive:
        names = set(archive.namelist())
        manifest = ET.fromstring(archive.read("extension.vsixmanifest"))
        types = ET.fromstring(archive.read("[Content_Types].xml"))
        about = json.loads(archive.read("extension/package.json"))
    space = "{http://schemas.microsoft.com/developer/vsx-schema/2011}"
    identity = manifest.find(f"{space}Metadata/{space}Identity")
    assert identity is not None
    found = [identity.get(key) for key in ("Id", "Version", "Publisher")]
    assert found == [about[key] for key in ("name", "version", "publisher")]
    assets = {a.get("Path") for a in manifest.iter(f"{space}Asset")}
    assert assets <= names
    main = f"extension/{about['main'].removeprefix('./')}"
    assert {main, "extension/depfloor.js", f"extension/{about['icon']}"} <= names
    suffixes = {t.get("Extension") for t in types}
    assert {Path(name).suffix for name in names} - {".xml"} <= suffixes


def test_icon() -> None:
    icon = (EXTENSION / "icon.png").read_bytes()
    assert icon[:8] == b"\x89PNG\r\n\x1a\n"
    assert [int.from_bytes(icon[i : i + 4]) for i in (16, 20)] == [128, 128]


def test_homebrew_update() -> None:
    rewrite = runpy.run_path(str(FORMULA.with_name("update.py")))["rewrite"]

    def release(name: str, digest: str) -> dict[str, Any]:
        url = f"https://files.pythonhosted.org/packages/aa/{name}-9.9.tar.gz"
        file = {"packagetype": "sdist", "yanked": False, "url": url, "digests": {"sha256": digest}}
        return {"info": {"name": name}, "urls": [file]}

    old = FORMULA.read_text(encoding="utf-8")
    names = {"depfloor": "a" * 64, "packaging": "b" * 64}
    new = rewrite(old, {name: release(name, digest) for name, digest in names.items()})
    assert len(new.splitlines()) == len(old.splitlines())
    for name, digest in names.items():
        assert re.search(rf'/{name}-9\.9\.tar\.gz"\s+sha256 "{digest}"', new)
    hostile = release("depfloor", "a" * 64)
    hostile["urls"][0]["url"] = 'https://files.pythonhosted.org/packages/x"\nsystem "x.tar.gz'
    with pytest.raises(SystemExit):
        rewrite(old, {"depfloor": hostile})


def test_workflows_name_exact_actions() -> None:
    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        for used in re.findall(r"uses: (\S+)", path.read_text(encoding="utf-8")):
            assert used == "./" or re.search(r"@[0-9a-f]{40}$", used), (path.name, used)
