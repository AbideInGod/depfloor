# ruff: noqa: E501
from __future__ import annotations

import json

import pytest
from conftest import FakeIndex
from test_javascript import RELEASES, FakeRegistry

from depfloor import cli
from depfloor.javascript.semver import SemVer

VERSIONS = ("1.0", "1.2", "1.5", "1.9", "2.0", "2.1")


@pytest.fixture
def python(tmp_path, monkeypatch):
    """A project that uses something added in lib 1.5."""
    (tmp_path / "app.py").write_text("import lib\nlib.g()\n", encoding="utf-8")
    old, new = {"lib/__init__.py": ""}, {"lib/__init__.py": "def g(): ..."}
    releases = {v: old if v < "1.5" else new for v in VERSIONS}
    monkeypatch.setattr(cli, "Index", lambda url: FakeIndex({"lib": releases}))
    return tmp_path


PROJECT = '[project]\nname = "app"\nversion = "1.0"\n'
SETUP_PY = "from setuptools import setup\nsetup(name='app', py_modules=['app'], install_requires="


@pytest.mark.parametrize(
    ("file", "before", "after"),
    [
        ("pyproject.toml", PROJECT + 'dependencies = ["lib>=1.0"]', 'dependencies = ["lib>=1.5"]'),
        ("pyproject.toml", PROJECT + "dependencies = ['Lib [x] >= 1.0, <2']", "['Lib [x] >= 1.5, <2']"),
        ("pyproject.toml", PROJECT + 'dependencies = ["lib~=1.0"]', '"lib~=1.0,>=1.5"'),
        ("pyproject.toml", PROJECT + 'dependencies = ["lib>1.0"]', '"lib>=1.5"'),
        ("pyproject.toml", PROJECT + 'dependencies = ["lib==1.*"]', '"lib==1.*,>=1.5"'),
        (
            "pyproject.toml",
            PROJECT + "optional-dependencies.x = [  # lib>=1.0\n  'lib>=1.0',\n]",
            "[  # lib>=1.0\n  'lib>=1.5',\n]",
        ),
        ("pyproject.toml", '[tool.poetry]\nname="app"\n[tool.poetry.dependencies]\nlib = "^1.0"', 'lib = "^1.5"'),
        ("pyproject.toml", '[tool.poetry]\nname="app"\n[tool.poetry.dependencies]\nlib = "~1"', 'lib = ">=1.5,<2"'),
        (
            "pyproject.toml",
            '[tool.poetry]\nname="app"\n[tool.poetry.dependencies.lib]\nversion = ">=1.0,<2"',
            'version = ">=1.5,<2"',
        ),
        ("setup.cfg", "[metadata]\nname = app\n[options]\ninstall_requires =\n  lib>=1.0\n", "  lib>=1.5\n"),
        ("setup.py", SETUP_PY + "['lib>=1.0,!=1.7'])", "['lib>=1.5,!=1.7']"),
        ("setup.py", "LIB = 'lib>=1.0'\n" + SETUP_PY + "[LIB])", "LIB = 'lib>=1.5'"),
    ],
)  # fmt: skip
def test_python_files(python, capsys, file, before, after):
    (python / file).write_bytes(before.replace("\n", "\r\n").encode())
    assert cli.main([str(python), "--fix"]) == 0, capsys.readouterr().out
    text = (python / file).read_bytes().decode()
    assert after.replace("\n", "\r\n") in text
    assert len(text.splitlines()) == len(before.splitlines())
    assert "no problems found" in capsys.readouterr().out


def test_requirements_files_and_nothing_else(python, capsys):
    body = (
        PROJECT
        + 'dynamic = ["dependencies"]\n[tool.setuptools.dynamic]\ndependencies.file = "r.txt"\n'
    )
    (python / "pyproject.toml").write_text(body, encoding="utf-8")
    (python / "r.txt").write_text("-r sub/more.txt\n", encoding="utf-8")
    (python / "sub").mkdir()
    (python / "sub" / "more.txt").write_text("lib>=1.0\n", encoding="utf-8")
    # This file is not where the tool looks, so it must say that it did nothing.
    assert cli.main([str(python), "--fix"]) == 1
    assert "could not raise lib: please edit it yourself" in capsys.readouterr().out
    (python / "sub" / "more.txt").rename(python / "more.txt")
    (python / "r.txt").write_text("-r more.txt\n", encoding="utf-8")
    (python / "other.txt").write_text("lib>=1.0\n", encoding="utf-8")
    assert cli.main([str(python), "--fix"]) == 0
    assert "fixed more.txt:1: lib: >=1.0 -> >=1.5" in capsys.readouterr().out
    assert (python / "other.txt").read_text(encoding="utf-8") == "lib>=1.0\n"


def test_other_places_with_the_same_text_stay(python):
    rest = '\n[dependency-groups]\ndev = ["lib>=1.0", "my-lib>=1.0", "lib-x>=1.0"]\n'
    (python / "pyproject.toml").write_text(
        PROJECT + 'dependencies = ["lib>=1.0"]' + rest, encoding="utf-8"
    )
    assert cli.main([str(python), "--fix"]) == 0
    assert (python / "pyproject.toml").read_text(encoding="utf-8").endswith(rest)


def test_a_range_that_would_become_empty_stays(python, capsys):
    body = (
        PROJECT + "dependencies = [\"lib>=1.0,<1.5; os_name=='nt'\", \"lib>=1.0; os_name!='nt'\"]"
    )
    (python / "pyproject.toml").write_text(body, encoding="utf-8")
    assert cli.main([str(python), "--fix"]) == 1
    text = (python / "pyproject.toml").read_text(encoding="utf-8")
    assert "lib>=1.0,<1.5; os_name=='nt'" in text
    assert "lib>=1.5; os_name!='nt'" in text


def test_nothing_to_fix_changes_nothing(python):
    body = PROJECT + 'dependencies = ["lib>=1.5"]'
    (python / "pyproject.toml").write_text(body, encoding="utf-8")
    assert cli.main([str(python), "--fix"]) == 0
    assert (python / "pyproject.toml").read_text(encoding="utf-8") == body


def test_json_stays_readable(python, capsys):
    (python / "pyproject.toml").write_text(PROJECT + 'dependencies = ["lib>=1"]', encoding="utf-8")
    assert cli.main([str(python), "--fix", "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["findings"] == []
    assert "fixed pyproject.toml:4" in captured.err


def test_fix_needs_to_locate(python):
    with pytest.raises(SystemExit):
        cli.main([str(python), "--fix", "--no-locate"])


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        ("^1.0.0", "^1.2.0"),
        ("~1.0.0 || ^1.1.0", "^1.2.0"),
        (">=1", ">=1.2.0"),
        ("1.x", "^1.2.0"),
        ("~1", ">=1.2.0 <2.0.0"),
        (">=1.0.0 <1.3.0", ">=1.2.0 <1.3.0"),
        ("1.0.0 - 1.2.5", ">=1.2.0 <=1.2.5"),
        ("^1.0.0 || ^2.0.0", "^1.2.0 || ^2.0.0"),
    ],
)
def test_npm(tmp_path, monkeypatch, declared, expected):
    releases = {"lib": {**RELEASES["lib"], "2.0.0": RELEASES["lib"]["1.3.0"]}}
    monkeypatch.setattr(cli, "Registry", lambda url: FakeRegistry(releases))
    text = f'{{\n\t"dependencies": {{"lib": "{declared}"}},\n\t"devDependencies": {{"lib": "1.0.0"}}\n}}\n'
    (tmp_path / "package.json").write_bytes(text.encode())
    (tmp_path / "index.js").write_text("import { g } from 'lib';", encoding="utf-8")
    assert cli.main([str(tmp_path), "--fix"]) == 0
    assert (tmp_path / "package.json").read_bytes().decode() == text.replace(declared, expected, 1)
    assert SemVer.parse("1.2.0") in FakeRegistry(releases).releases("lib")[0]


def test_extras_stay_installable(python, capsys):
    body = PROJECT + 'dependencies = ["lib>=1.0,<2"]\noptional-dependencies.x = ["lib==1.2"]'
    (python / "pyproject.toml").write_text(body, encoding="utf-8")
    assert cli.main([str(python), "--fix"]) == 1
    assert "could not raise lib" in capsys.readouterr().out
    assert (python / "pyproject.toml").read_text(encoding="utf-8") == body


def test_a_failed_write_changes_nothing(python, monkeypatch, capsys):
    body = PROJECT + 'dependencies = ["lib>=1.0"]'
    (python / "pyproject.toml").write_text(body, encoding="utf-8")

    def full(self, target):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("pathlib.Path.replace", full)
    assert cli.main([str(python), "--fix"]) == 2
    error = capsys.readouterr().err
    assert "cannot write the fix, so no file changed" in error
    assert "internal error" not in error
    assert (python / "pyproject.toml").read_text(encoding="utf-8") == body
    assert sorted(p.name for p in python.iterdir()) == ["app.py", "pyproject.toml"]


def test_files_outside_the_project_stay(python, tmp_path_factory, capsys):
    outside = tmp_path_factory.mktemp("outside") / "pyproject.toml"
    body = PROJECT + 'dependencies = ["lib>=1.0"]'
    outside.write_text(body, encoding="utf-8")
    try:
        (python / "pyproject.toml").symlink_to(outside)
    except OSError:
        pytest.skip("links are not allowed here")
    assert cli.main([str(python), "--fix"]) == 2
    assert "outside of the project" in capsys.readouterr().err
    assert outside.read_text(encoding="utf-8") == body
