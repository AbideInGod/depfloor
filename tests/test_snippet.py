import io
import json
from datetime import date

import pytest
from conftest import FakeIndex

from depfloor import cli, snippet
from depfloor.index import PackageIndexError
from depfloor.metadata import ProjectError

TODAY = date(2026, 1, 1)
PACKAGES = {
    "lib": {
        "1.0": {"lib.py": "def gone(): pass\ndef create(size, color=1): pass"},
        "2.0": {"lib.py": "def create(size, color=1): pass\nclass Box:\n    def open(self): pass"},
    },
    "pyyaml": {"6.0": {"yaml/__init__.py": "def load(): pass"}},
    "other": {"1.0": {"something.py": ""}},
    "google-cloud-storage": {"1.0": {"google/cloud/storage/__init__.py": "class Client: pass"}},
}


class Index(FakeIndex):
    def releases(self, name, pythons):
        if name not in self.archives:
            raise PackageIndexError("HTTP 404 for the page of the package")
        return super().releases(name, pythons)


@pytest.fixture(autouse=True)
def index(monkeypatch: pytest.MonkeyPatch) -> Index:
    found = Index(PACKAGES)
    monkeypatch.setattr(snippet, "Index", lambda url: found)
    return found


@pytest.fixture(autouse=True)
def few(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snippet, "MANY", 2)


def python(code: str, **versions: str) -> snippet.Report:
    return snippet.check(code, "python", versions, today=TODAY)


def texts(report: snippet.Report) -> list[str]:
    return [p.text for p in report.problems]


def test_names_that_exist():
    found = python("import os, lib, yaml\nlib.create(1, color=2)\nlib.Box().open()\nyaml.load()\n")
    assert not found.problems
    assert [(p.package, p.version) for p in found.packages] == [("lib", "2.0"), ("pyyaml", "6.0")]


def test_a_made_up_package():
    found = python("import os\nimport fastlib_pro\n")
    # The package of a module can have any name, so this is no proof.
    assert not found.problems
    assert not found.is_complete
    assert "PyPI has no package fastlib_pro" in found.unknown[0].text
    assert found.unknown[0].line == 2


def test_a_package_that_is_only_tried():
    found = python("try:\n    import fastlib_pro\nexcept ImportError:\n    fastlib_pro = None\n")
    assert not found.problems
    assert found.unsure == ["fastlib_pro"]


def test_made_up_and_removed_names():
    found = python("import lib\nlib.creat(1)\nlib.gone()\nlib.create(1, colour=2)\n")
    assert [p.symbol for p in found.problems] == ["lib.creat", "lib.gone", "lib.create(colour=)"]
    assert "may be made up" in found.problems[0].text
    assert "removed in 2.0" in found.problems[1].text
    assert [p.similar for p in found.problems] == ["lib.create", "", "color="]


def test_another_version():
    assert not python("import lib\nlib.gone()\n", lib="1.0").problems
    found = python("import lib\nlib.gone()\n", lib="3.0")
    assert found.failed == [("lib", "there is no release 3.0")]


def test_a_package_without_the_module():
    found = python("import other\n")
    assert not found.problems
    assert "without a module other" in found.unknown[0].text
    assert not found.is_complete


def test_a_module_that_packages_share():
    code = "from google.cloud import storage, vision\nstorage.Client()\nstorage.Clientt()\n"
    found = python(code)
    assert [p.package for p in found.packages] == ["google-cloud-storage"]
    # Another package may have it.
    assert "google.cloud.vision" in found.unsure
    assert "google.cloud.vision" not in [p.symbol for p in found.problems]


def test_a_package_that_is_new():
    recent = snippet.Found("x", "x", "1", date(2025, 12, 1))
    assert recent.is_new(TODAY)
    assert not snippet.Found("x", "x", "1", date(2025, 1, 1)).is_new(TODAY)
    assert not snippet.Found("x", "x", "1").is_new(TODAY)


def test_code_that_cannot_be_read():
    with pytest.raises(ProjectError, match="line 1"):
        python("import (")
    with pytest.raises(ProjectError, match="larger"):
        python("#" * (snippet.MAX_CODE + 1))
    with pytest.raises(ProjectError, match="not for piet"):
        snippet.check("", "piet")


def test_the_command(tmp_path, monkeypatch, capsys):
    file = tmp_path / "x.py"
    file.write_text("import lib\nlib.creat(1)\n")
    assert cli.main(["snippet", str(file)]) == 1
    assert "line 2: lib.creat does not exist in lib 2.0" in capsys.readouterr().out
    stdin = io.TextIOWrapper(io.BytesIO(b"import lib\nlib.gone()\n"))
    monkeypatch.setattr("sys.stdin", stdin)
    assert cli.main(["snippet", "-", "--with", "lib@1.0", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["packages"][0]["version"] == "1.0"
    assert cli.main(["snippet", str(file), "--with", "lib"]) == 2
    (tmp_path / "uv.lock").write_text('[[package]]\nname = "lib"\nversion = "1.0"\n')
    file.write_text("import lib\nlib.gone()\n")
    assert cli.main(["snippet", str(file), "--path", str(tmp_path)]) == 0


def test_javascript(monkeypatch):
    from test_javascript import FakeRegistry

    class Registry(FakeRegistry):
        def releases(self, name):
            if name not in self.packages:
                raise PackageIndexError("HTTP 404 for the package")
            return super().releases(name)

    names = {"index.js": "export function parse() {}\nexport const size = 1;"}
    fake = Registry({"pack": {"1.0.0": names}})
    monkeypatch.setattr(snippet, "Registry", lambda url: fake)
    monkeypatch.setattr(snippet, "_npm_start", lambda registry, name: date(2025, 12, 1))
    code = (
        'import fs from "node:fs";\nimport { parse, parze } from "pack";\n'
        'import made from "pack-made-up";\nimport own from "./own";\nimport a from "@/a";\n'
    )
    found = snippet.check(code, "javascript", today=TODAY)
    assert [(p.symbol, p.similar) for p in found.problems] == [
        ("pack.parze", "pack.parse"),
        ("pack-made-up", ""),
    ]
    assert found.unsure == []
    assert "pack is new" in found.warnings[0]


def test_nothing_to_check_is_no_pass(tmp_path, capsys):
    file = tmp_path / "x.py"
    file.write_text("import os\nx = 1\n")
    assert cli.main(["snippet", str(file)]) == 2
    assert "nothing to check" in capsys.readouterr().out


def test_a_package_that_only_has_the_same_name(monkeypatch):
    monkeypatch.setattr(snippet, "MANY", 20)
    found = python("import lib\nlib.creat()\n")
    assert not found.problems
    assert "may be another package" in found.unknown[0].text
    # It is the right one if it has something else that the code uses, or the project needs it.
    assert python("import lib\nlib.creat()\nlib.Box()\n").problems
    assert python("import lib\nlib.creat()\n", lib="2.0").problems


def test_a_package_with_a_usual_other_name(index):
    index.archives["python-thing"] = Index({"x": {"1.0": {"thing.py": "def a(): pass"}}}).archives[
        "x"
    ]
    index.data.update(Index({"x": {"1.0": {"thing.py": "def a(): pass"}}}).data)
    found = python("import thing\nthing.a()\n")
    assert [p.package for p in found.packages] == ["python-thing"]


def test_types_in_typescript(monkeypatch):
    from test_javascript import FakeRegistry

    own = {
        "index.js": "export const f = 1;",
        "index.d.ts": "export const f: number; export interface Options {}",
    }
    old = {"index.js": "exports.g = 1;"}
    packages = {
        "own": {"1.0.0": own},
        "old": {"1.0.0": old},
        "@types/old": {"1.0.0": {"index.d.ts": "export type Request = string;"}},
        "@types/only-types": {"1.0.0": {"index.d.ts": "export type A = string;"}},
        "open": {"1.0.0": {**old, "index.d.ts": 'export * from "elsewhere";'}},
    }
    monkeypatch.setattr(snippet, "Registry", lambda url: FakeRegistry(packages))
    monkeypatch.setattr(snippet, "_npm_start", lambda registry, name: None)
    code = (
        'import { f, Options, Optionss } from "own";\nimport { g, Request, Reqest } from "old";\n'
        'import { A } from "only-types";\nimport { B } from "open";\nimport x from "utils/x";\n'
    )
    found = snippet.check(code, "javascript", today=TODAY)
    assert [p.symbol for p in found.problems] == ["own.Optionss", "old.Reqest"]
    assert found.unsure == ["open.B", "utils"]


def test_the_versions_that_a_project_allows(tmp_path, capsys):
    file = tmp_path / "x.py"
    file.write_text("import lib\nlib.gone()\n")
    (tmp_path / "requirements.txt").write_text("lib<2\n")
    assert cli.main(["snippet", str(file), "--path", str(tmp_path)]) == 0
    assert "lib 1.0" in capsys.readouterr().out
