"""Comparing all of two versions, and what sets that up."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import FakeIndex
from test_java import PRIVATE, PUBLIC, compiled
from test_java import package as java_package
from test_javascript import package as js_package
from test_rust import make_crate

from depfloor import cli, diff, mcp, report, suite, workflows
from depfloor.api import read_wheel
from depfloor.metadata import ProjectError


def compared(old: object, new: object, language: str = "python") -> diff.Diff:
    result = diff.Diff("lib", language, "1.4.0", "1.5.0")
    diff.compare(old, new, result)
    return result


def python(old: str | dict[str, str], new: str | dict[str, str]) -> diff.Diff:
    from conftest import make_wheel

    packages = [
        read_wheel(make_wheel(files if isinstance(files, dict) else {"lib.py": files}))
        for files in (old, new)
    ]
    return compared(*packages)


def lines(changes: list[diff.Change]) -> list[str]:
    return [f"{c.name}: {c.detail}" if c.detail else c.name for c in changes]


# -- Python ----------------------------------------------------------------


def test_removed_and_added():
    found = python(
        "def a(): pass\ndef b(): pass\ndef _c(): pass\nXY = 1\nimport os\n",
        "def a(): pass\ndef d(): pass\ndef _e(): pass\n",
    )
    assert lines(found.removed) == ["lib.XY", "lib.b"]
    assert lines(found.added) == ["lib.d"]
    assert (found.level, found.next, found.is_announced) == ("major", "2.0.0", False)


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("f(a, b=1)", "f(a)", ["no longer takes `b`"]),
        ("f(a)", "f(a, b)", ["now requires `b`"]),
        ("f(a)", "f(a, *, b)", ["now requires `b`"]),
        ("f(a, b=1)", "f(a, *, b=1)", ["now takes at most 1 positional argument"]),
        ("f(a, b=1)", "f(a, c=1, b=1)", ["`b` is in another position"]),
        ("f(a, b=1)", "f(a, b=1, c=2)", []),
        ("f(a)", "f(a, *args, **more)", []),
        ("f(a, b=1)", "f(a, **more)", ["now takes at most 1 positional argument"]),
        ("f(a, _b=1)", "f(a)", ["now takes at most 1 positional argument"]),
        ("f(a, b)", "f(a, b=1)", []),
    ],
)
def test_parameters(old: str, new: str, expected: list[str]):
    found = python(f"def {old}: pass", f"def {new}: pass")
    assert [c.detail for c in found.changed] == expected
    assert not found.removed
    assert not found.added


def test_decorated_functions_are_not_judged():
    found = python("@x\ndef f(a): pass", "@x\ndef f(b): pass")
    assert not found.changed
    assert not found.breaks


def test_defaults_and_async():
    found = python(
        "def f(a=1, b='x'): pass\ndef g(): pass", "def f(a=2, b='x'): pass\nasync def g(): pass"
    )  # noqa: E501
    assert lines(found.defaults) == ["lib.f: `a` is 2 by default, not 1"]
    assert lines(found.changed) == ["lib.g: is now async"]
    assert not python("def f(a=1): pass", "def f(a=2): pass").breaks


def test_classes():
    old = """
class A:
    kind = 1
    def __init__(self, x, y=1):
        self.x = x
    def m(self, a): pass
    def gone(self): pass
    @staticmethod
    def s(a): pass
"""
    new = """
class A:
    def __init__(self, x):
        self.x = x
        self.kind = 1
    def m(self, a, b): pass
    @staticmethod
    def s(a, b=1): pass
"""
    found = python(old, new)
    assert lines(found.removed) == ["lib.A.gone"]
    assert lines(found.changed) == ["lib.A: no longer takes `y`", "lib.A.m: now requires `b`"]


def test_members_of_private_bases_and_removed_classes():
    old = "class _B:\n    def m(self): pass\n    def n(self): pass\nclass A(_B): pass\nclass C:\n    def x(self): pass\n"  # noqa: E501
    new = "class _B:\n    def m(self): pass\nclass A(_B): pass\n"
    assert lines(python(old, new).removed) == ["lib.A.n", "lib.C"]


def test_self_is_no_parameter():
    old = "class A:\n    @classmethod\n    def m(cls, a): pass\n"
    new = "class A:\n    @staticmethod\n    def m(a): pass\n"
    assert not python(old, new).changed


def test_one_thing_with_several_names():
    core = "class A:\n    def m(self): pass\n"
    old = {"lib/__init__.py": "from .core import A", "lib/core.py": core}
    new = {"lib/__init__.py": "", "lib/core.py": core}
    assert lines(python(old, new).removed) == ["lib.A: still there as lib.core.A"]
    # What a module that is no package imports is not a part of it.
    old = {"lib/__init__.py": "", "lib/a.py": "from .b import x", "lib/b.py": "x = 1"}
    new = {"lib/__init__.py": "", "lib/a.py": "", "lib/b.py": "x = 1"}
    assert not python(old, new).breaks


def test_exports_and_stars():
    old = {
        "lib/__init__.py": "from ._a import *\nimport os\n",
        "lib/_a.py": "__all__ = ['x', 'y']\nx = y = z = 1",
    }
    new = {**old, "lib/_a.py": "__all__ = ['x']\nx = y = 1"}
    assert lines(python(old, new).removed) == ["lib.y"]


def test_uncertain_names_are_counted():
    found = python("a = 1\nb = 2\n", "def __getattr__(name): return find(name)\n")
    assert not found.breaks
    assert found.unsure == ["lib.a", "lib.b"]
    assert found.is_empty
    assert "Too little" in report.diff(found)


# -- other languages -------------------------------------------------------


def test_javascript():
    old = js_package({"index.js": "export const a = 1, b = 2, _c = 3; export default a"})
    new = js_package({"index.js": "export const a = 1, d = 2; export default a"})
    found = compared(old, new, "javascript")
    assert lines(found.removed) == ["lib.b"]
    assert lines(found.added) == ["lib.d"]
    assert not found.is_open


def test_javascript_subpaths():
    exports = {".": "./index.js", "./x": "./x.js", "./package.json": "./package.json"}
    files = {"index.js": "export const a = 1", "x.js": "export const b = 1"}
    old = js_package(files, exports=exports)
    del files["x.js"]  # Else older tools still find it.
    new = js_package(files, exports={".": "./index.js"})
    assert lines(compared(old, new, "javascript").removed) == ["lib/x"]


def test_names_that_javascript_makes_while_it_runs():
    old = js_package({"index.js": "for (const k of keys) exports[k] = make(k); exports.a = 1"})
    found = compared(old, old, "javascript")
    assert found.is_open
    assert "while it runs" in report.diff(found)


def test_rust():
    old = make_crate(
        "pub fn a() {} fn b() {} #[doc(hidden)] pub fn c() {} pub struct S;"
        "impl S { pub fn new() {} fn own() {} pub(crate) fn inner() {}"
        " #[doc(hidden)] pub fn odd() {} pub const unsafe fn far() {} }"
        "impl Clone for S { fn clone() {} } pub enum E { One, Two } pub mod m { pub fn x() {} }"
    )
    new = make_crate("pub struct S; impl S { pub fn new() {} } pub enum E { One } pub fn z() {}")
    found = compared(old, new, "rust")
    assert lines(found.removed) == ["lib::E::Two", "lib::S::far", "lib::a", "lib::m"]
    assert lines(found.added) == ["lib::z"]


def test_modules_of_rust_that_are_in_themselves():
    crate = make_crate(
        "pub mod a { pub use crate::b; pub fn x() {} } pub mod b { pub use crate::a; }"
    )
    found = compared(crate, crate, "rust")
    assert not found.breaks
    assert found.names < 50


def test_java():
    old = java_package(
        compiled("p/A", a=PUBLIC, b=PUBLIC, c=PRIVATE),
        compiled("p/B"),
        compiled("p/internal/C"),
        compiled("p/D", flags=0),
    )
    new = java_package(compiled("p/A", a=PUBLIC, d=PUBLIC))
    found = compared(old, new, "java")
    assert lines(found.removed) == ["p.A.b", "p.B"]
    assert lines(found.added) == ["p.A.d"]


def test_overloads_of_java():
    class_file = compiled("p/A", a=PUBLIC)
    old = java_package(class_file)
    new = java_package(class_file.replace(b"\x00\x03()V", b"\x00\x03()I"))
    assert lines(compared(old, new, "java").changed) == ["p.A.a: () no longer returns void"]
    new = java_package(class_file.replace(b"\x00\x03()V", b"\x00\x04(I)V"))
    assert lines(compared(old, new, "java").changed) == ["p.A.a: no longer accepts ()"]
    # It may be in a class above, which is not in the package.
    above = compiled("p/A", parent="q/Z", a=PUBLIC).replace(b"\x00\x03()V", b"\x00\x04(I)V")
    assert not compared(old, java_package(above), "java").changed


def test_names_of_java_types():
    assert diff._types("I[Ljava/lang/String;[[JLa/B$C;") == "int, String[], long[][], C"


# -- versions --------------------------------------------------------------


@pytest.mark.parametrize(
    ("old", "breaks", "adds", "expected"),
    [
        ("1.4.2", True, False, "2.0.0"),
        ("1.4.2", False, True, "1.5.0"),
        ("1.4.2", False, False, "1.4.3"),
        ("0.4.2", True, True, "0.5.0"),
        ("0.4.2", False, True, "0.4.3"),
        ("2.0", True, False, "3.0.0"),
        ("2024.1", True, False, ""),
        ("main", True, False, ""),
    ],
)
def test_next_version(old: str, breaks: bool, adds: bool, expected: str):
    change = [diff.Change("a")]
    found = diff.Diff("lib", "python", old, "", 9, change * breaks, added=change * adds)
    assert found.next == expected


# -- the commands ----------------------------------------------------------


@pytest.fixture
def index(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeIndex(
        {
            "lib": {
                "1.0": {"lib.py": "def a(): pass\ndef b(): pass"},
                "1.1": {"lib.py": "def a(): pass"},
                "1.2": {"lib.py": "def a(): pass\ndef c(): pass"},
                "2.0rc1": {"lib.py": ""},
            }
        }
    )
    monkeypatch.setattr(diff, "Index", lambda url: fake)


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    code = cli.main(["diff", *args])
    out = capsys.readouterr()
    return code, out.out + out.err


def test_two_releases(index: None, capsys: pytest.CaptureFixture[str]):
    code, text = run(capsys, "lib", "1.0", "1.1", "--language", "python")
    assert code == 1
    assert "Removed (1):\n  lib.b\n" in text
    assert "although by semantic versioning only 2.0.0 should" in text
    code, text = run(capsys, "lib", "1.1", "--language", "python")
    assert (code, "1.1 compared with 1.2" in text) == (0, True)
    code, text = run(capsys, "lib", "1.0", "1.1", "--language=python", "--format=json")
    assert json.loads(text)["removed"] == [{"name": "lib.b", "detail": ""}]
    for wrong in (["1.1", "1.0"], ["1.1", "1.1"], ["9"], []):
        assert run(capsys, "lib", *wrong, "--language", "python")[0] == 2


@pytest.fixture
def own(tmp_path: Path, index: None) -> Path:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "lib"\nversion = "1.2"\ndependencies = []\n'
        '[build-system]\nbuild-backend = "hatchling.build"\n'
    )
    (tmp_path / "lib.py").write_text("def a(): pass\n")
    return tmp_path


def test_own_project(own: Path, capsys: pytest.CaptureFixture[str]):
    code, text = run(capsys, f"--path={own}")
    assert code == 1
    assert "lib.c" in text
    assert "the next version is 2.0.0; the project says 1.2" in text
    manifest = own / "pyproject.toml"
    manifest.write_text(manifest.read_text().replace('"1.2"', '"2.0"'))
    code, text = run(capsys, f"--path={own}")
    assert (code, "says so already" in text) == (0, True)
    assert run(capsys, f"--path={own}", "--against", "1.1")[0] == 0


def test_what_the_build_makes_is_not_missing(own: Path, capsys: pytest.CaptureFixture[str]):
    manifest = own / "pyproject.toml"
    manifest.write_text(manifest.read_text().replace("hatchling.build", "maturin"))
    (own / "lib.py").unlink()
    (own / "lib").mkdir()
    (own / "lib" / "__init__.py").write_text("def a(): pass\n")
    code, text = run(capsys, f"--path={own}")
    assert (code, "Removed" in text) == (0, False)
    assert "1 of 3 names could not be judged for sure" in text


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_against_git(own: Path, capsys: pytest.CaptureFixture[str]):
    def git(*args: str) -> None:
        who = ("-c", "user.name=a", "-c", "user.email=a@example.org")
        subprocess.run(["git", "-C", str(own), *who, *args], check=True, capture_output=True)

    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "x", "--no-gpg-sign")
    git("tag", "v1")
    (own / "lib.py").write_text("def z(): pass\n")
    code, text = run(capsys, f"--path={own}", "--against-git", "v1")
    assert (code, "Removed (1):\n  lib.a" in text) == (1, True)
    assert run(capsys, f"--path={own}", "--against-git", "nothing")[0] == 2
    assert run(capsys, f"--path={own}", "--against-git=--output=x")[0] == 2
    assert not (own / "x").exists()


def test_markdown_cannot_be_escaped():
    found = diff.Diff("lib", "python", "1.0", "<b>2", 3, [diff.Change("a`b\n::error::x", "<i>")])
    text = report.diff_as_markdown(found)
    assert "<b>" not in text
    assert "<i>" not in text
    assert "a'b" in text
    assert "\n::error" not in text


def test_for_assistants(index: None):
    given = {"package": "lib", "old": "1.0", "new": "1.1", "language": "python"}
    answer = mcp._call("compare_versions", given)
    assert json.loads(answer["content"][0]["text"])["breaks"] is True


# -- running tests ---------------------------------------------------------


def test_options_for_tests(tmp_path: Path):
    manifest = tmp_path / "pyproject.toml"
    manifest.write_text(
        '[project]\nname = "a"\n[project.optional-dependencies]\nfast = []\ntest = []\n'
        "[dependency-groups]\ndev = []\n"
    )
    assert suite._options(tmp_path, []) == ([], "[test]")
    assert suite._options(tmp_path, ["dev", "fast"]) == (["--group", "dev"], "[fast]")
    with pytest.raises(ProjectError):
        suite._options(tmp_path, ["other"])


def test_what_is_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "a"\nversion = "1"\n')
    steps: list[list[str]] = []

    def fake(command: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
        steps.append([str(c) for c in command])
        is_old = any("lowest-direct" in step for step in steps[-4:])
        code = int("-c" in command and is_old)
        return subprocess.CompletedProcess(command, code, b"b==1.0\n", b"")

    monkeypatch.setattr(suite.subprocess, "run", fake)
    monkeypatch.setattr(suite.shutil, "which", lambda name, path=None: name)
    code = cli.main(["test", f"--path={tmp_path}", "--at", "b==2", "--", "python", "-c", "x"])
    text = capsys.readouterr().out
    assert code == 1
    assert "failed: oldest versions (exit code 1)" in text
    assert "passed: newest versions, with b==2" in text
    assert "The oldest versions were: b==1.0" in text
    assert any("lowest-direct" in s and "--editable" in s for s in steps)
    assert sum("b==2" in s for s in steps) == 1
    assert cli.main(["test", f"--path={tmp_path}", "--at=--index-url=x"]) == 2


@pytest.mark.skipif(
    not shutil.which("uv") or not os.environ.get("DEPFLOOR_NETWORK"), reason="installs packages"
)
def test_run_for_real(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "a"\nversion = "1"\ndependencies = ["idna>=3"]\n'
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'
    )
    (tmp_path / "a.py").write_text("")
    code = "import idna; assert idna.__version__ != '3.0'"
    assert cli.main(["test", f"--path={tmp_path}", "--", "python", "-c", code]) == 1


# -- setting it up ---------------------------------------------------------


def test_setup(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "a"\n')
    assert cli.main(["init", f"--path={tmp_path}"]) == 2  # no repository
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/master\n")
    assert cli.main(["init", f"--path={tmp_path}", "--tests", "--diff", "--updates"]) == 0
    workflow = tmp_path / ".github" / "workflows" / "depfloor.yml"
    text = workflow.read_text()
    assert "branches: ['master']" in text
    assert all(part in text for part in ("upgrade: true", "diff: true", ' test --path "$FOLDER"\n'))
    assert "package-ecosystem: pip" in (tmp_path / ".github" / "dependabot.yml").read_text()
    workflow.write_text("mine")
    assert cli.main(["init", f"--path={tmp_path}"]) == 0
    assert workflow.read_text() == "mine"
    assert "kept" in capsys.readouterr().out
    workflow.unlink()
    assert cli.main(["init", f"--path={tmp_path}", "--comment", "--security-tab"]) == 0
    text = workflow.read_text(encoding="utf-8")
    assert "comment: true" in text
    assert "pull-requests: write" in text
    assert "security-tab: true" in text
    assert "security-events: write" in text


def test_setup_with_strange_names(tmp_path: Path):
    text = workflows._workflow(tmp_path, [("it's $(x)", "python")], True, True, True, True)
    assert "path: 'it''s $(x)'" in text
    assert "all: true" in text
    assert "FOLDER: 'it''s $(x)'" in text
    with pytest.raises(ProjectError):
        workflows._workflow(
            tmp_path, [("a${{ github.head_ref }}", "python")], True, False, False, False
        )


# -- what a review found ---------------------------------------------------


def test_a_javascript_package_that_was_a_function():
    old = js_package({"index.js": "module.exports = function (a) {}"})
    new = js_package({"index.js": "module.exports = { a: 1 }"})
    found = compared(old, new, "javascript")
    assert "can no longer be called" in found.changed[0].detail
    assert not compared(old, old, "javascript").breaks
    unclear = js_package({"index.js": "module.exports = make(1)"})
    assert compared(old, unclear, "javascript").unsure == ["lib"]


def test_files_next_to_the_manifest():
    old = js_package({"index.js": "exports.a = 1", "v4.js": "exports.b = 1", "gulpfile.js": ""})
    new = js_package({"index.js": "exports.a = 1"})
    assert lines(compared(old, new, "javascript").removed) == ["lib/v4"]


def test_what_cannot_be_judged_is_counted():
    head = "from dataclasses import dataclass\n@dataclass\nclass A:\n    x: int\n"
    assert python(head, head + "    y: int\n").unsure == ["lib.A"]
    old = "class A:\n    def m(self): pass\n"
    new = "class A:\n    @property\n    def m(self): pass\n"
    assert python(old, new).unsure == ["lib.A.m"]
    assert python("def f(a): pass", "@x\ndef f(a): pass").unsure == ["lib.f"]
    assert not python(old, old).unsure


def test_more_ways_to_call():
    found = python("def f(a): pass", "def f(a, b=1): pass")
    assert (found.level, lines(found.extended)) == ("minor", ["lib.f: now also takes `b`"])
    assert python("def f(a): pass", "def f(a, b): pass").extended == []


def test_a_function_that_hands_on_what_can_be_awaited():
    new = "def f(a): return _f(a)\nasync def _f(a): pass"
    assert not python("async def f(a): pass", new).changed
    assert python("async def f(a): pass", "def f(a): return 1").changed


def test_no_tests_and_no_globals():
    found = python({"lib.py": "a = 1"}, {"lib.py": "a = 1\nglobals()['x'] = 1", "test_lib.py": ""})
    assert not found.added


def test_overloads_next_to_an_interface_of_java_itself():
    class_file = compiled("p/A", interfaces=["java/io/Closeable"], a=PUBLIC)
    new = class_file.replace(b"\x00\x03()V", b"\x00\x04(I)V")
    found = compared(java_package(class_file), java_package(new), "java")
    assert lines(found.changed) == ["p.A.a: no longer accepts ()"]
    above = compiled("p/A", parent="q/Z", a=PUBLIC)
    new = above.replace(b"\x00\x03()V", b"\x00\x04(I)V")
    assert compared(java_package(above), java_package(new), "java").unsure == ["p.A.a"]


def test_private_functions_and_foreign_globs_of_rust():
    old = make_crate("pub struct S; impl S { pub fn go() {} pub fn x() {} }")
    new = make_crate("pub struct S; impl S { fn go() {} #[doc(hidden)] pub fn x() {} }")
    assert lines(compared(old, new, "rust").removed) == ["lib::S::go"]
    old = make_crate("pub use foo::*; pub fn a() {}", '[dependencies]\nfoo = "1"\n')
    assert compared(old, new, "rust").is_open


def test_too_little_is_no_pass_for_programs():
    content = json.loads(report.diff_as_json(diff.Diff("a", "rust", "1.0", "1.1")))
    assert (content["level"], content["next_version"], content["complete"]) == (None, None, False)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("5ca2797", None), ("release-1.4.0", (1, 4, 0)), ("v2", (2, 0, 0)), ("1.0rc1", (1, 0, 0)),
     ("main", None), ("lib@1.2.3", (1, 2, 3)), ("1234567", None)],
)  # fmt: skip
def test_numbers(text: str, expected: tuple[int, int, int] | None):
    assert diff._numbers(text) == expected


def test_many_names_are_quick():
    source = "\n".join(f"def f{i}(): pass" for i in range(6000))
    assert len(python(source, "x = 1").removed) == 6000


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ("[tool.setuptools.package-dir]\nlib = 'x'", True),
        ("[tool.setuptools.package-dir]\n'' = 'src'", False),
        ("[tool.hatch.build.targets.wheel.force-include]\na = 'b'", True),
        ("[tool.hatch.build.hooks.custom]", True),
        ("[tool.hatch.build.targets.wheel]\npackages = ['src/lib']", False),
        ("[[tool.setuptools.ext-modules]]\nname = 'a'", True),
        ("[tool.poetry]\npackages = [{include = 'lib'}]", False),
    ],
)
def test_builds_that_move_files(tmp_path: Path, settings: str, expected: bool):
    (tmp_path / "pyproject.toml").write_text(
        f"[build-system]\nbuild-backend = 'hatchling.build'\n{settings}\n"
    )
    assert diff._builds_code(tmp_path) is expected


def test_a_package_called_target(own: Path):
    (own / "target").mkdir()
    (own / "target" / "a.py").write_text("")
    assert "target/a.py" in diff._tree(own)
    (own / "target" / "CACHEDIR.TAG").write_text("")
    assert "target/a.py" not in diff._tree(own)


def test_version_in_the_source(own: Path, capsys: pytest.CaptureFixture[str]):
    manifest = own / "pyproject.toml"
    manifest.write_text(manifest.read_text().replace('version = "1.2"', 'dynamic = ["version"]'))
    (own / "lib.py").write_text('__version__ = "2.0.0"\ndef a(): pass\n')
    assert run(capsys, f"--path={own}")[0] == 0


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_git_runs_no_filters_and_leaves_nothing_out(own: Path):
    def git(*args: str) -> None:
        who = ("-c", "user.name=a", "-c", "user.email=a@example.org")
        subprocess.run(["git", "-C", str(own), *who, *args], check=True, capture_output=True)

    (own / "two").mkdir()
    (own / "two" / "__init__.py").write_text("x = 1\n")
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "x", "--no-gpg-sign")
    git("config", "filter.x.smudge", "echo ran > ran.txt; cat")
    (own / ".gitattributes").write_text("* filter=x\ntwo export-ignore\n")
    git("add", ".gitattributes")
    git("commit", "-qm", "y", "--no-gpg-sign")
    found = diff._from_git(own, "HEAD")
    assert found["two/__init__.py"] == b"x = 1\n"
    assert not (own / "ran.txt").exists()


def test_uv_is_not_led_to_another_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("UV_PYTHON", "elsewhere")
    monkeypatch.setenv("UV_SYSTEM_PYTHON", "1")
    place = suite._Place("uv", tmp_path, tmp_path / "env")
    assert not place._env().keys() & {"UV_PYTHON", "UV_SYSTEM_PYTHON"}
    assert str(tmp_path) in place._here()[1]
    assert "idna 3.6 instead of 3.0" in place._replaced(["idna==3.0", "b==1"], ["idna==3.6"])
