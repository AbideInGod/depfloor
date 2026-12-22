import json
from pathlib import Path

import pytest
from conftest import FakeIndex

from depfloor import cli

OLD = """
import warnings

def old(x):
    warnings.warn("use `new` instead", DeprecationWarning)
def gone(): pass
def other(): pass
def moved(a, b): return a
def call(a, b=1, c=2): pass
def option(proxies=None): pass
class C:
    def first(self, a):
        x = open(a)
        return x
    def named(self, a, b): pass
"""
NEW = """
def new(x): pass
def other(): pass
def call(a, *, b=1, c=2): pass
def option(proxy=None): pass
class C:
    def second(self, a):
        x = open(a)
        return x
    def named(self, a, *, b): pass
"""
LIB = {
    "1.0": {"lib/__init__.py": OLD, "lib/place.py": ""},
    "2.0": {"lib/__init__.py": NEW, "lib/place.py": "def moved(a, b): return a"},
}


@pytest.fixture
def change(tmp_path: Path, monkeypatch, capsys):
    """Change the code, and return what it is then."""
    monkeypatch.setattr(cli, "Index", lambda url: FakeIndex({"lib": LIB}))
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "app"\nversion = "0"\ndependencies = ["lib"]\n'
    )
    (tmp_path / "uv.lock").write_text('[[package]]\nname = "lib"\nversion = "1.0"\n')

    def run(code: str | bytes, *options: str) -> str:
        file = tmp_path / "app.py"
        file.write_bytes(code if isinstance(code, bytes) else code.encode())
        run.code = cli.main(["migrate", "--path", str(tmp_path), "--write", *options])
        run.text = capsys.readouterr().out
        return file.read_bytes().decode()

    return run


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("import lib\nlib.old(1)\n", "import lib\nlib.new(1)\n"),
        ("import lib as l\nx = [l.old(l.old(1))]\n", "import lib as l\nx = [l.new(l.new(1))]\n"),
        ("import lib\r\nlib . old(1)\r\n", "import lib\r\nlib . new(1)\r\n"),
        ("import lib\ns = 'é', lib.old\n", "import lib\ns = 'é', lib.new\n"),
        ("\ufeffimport lib\nlib.old\n", "\ufeffimport lib\nlib.new\n"),
        # The rest of the file keeps its name.
        ("from lib import old\nold(1)\n", "from lib import new as old\nold(1)\n"),
        ("from lib import old as o\no(1)\n", "from lib import new as o\no(1)\n"),
        (
            "from lib import (  # why\n    old,\n    other,\n)\n",
            "from lib import (  # why\n    new as old,\n    other,\n)\n",
        ),
        ("from lib import moved\n", "from lib.place import moved\n"),
        (
            "def f():\n    from lib import other, moved as m, old\n",
            "def f():\n    from lib import other, new as old\n"
            "    from lib.place import moved as m\n",
        ),
        ("import lib\nlib.option(proxies=1)\n", "import lib\nlib.option(proxy=1)\n"),
        ("import lib\nlib.option(proxies = 1)\n", "import lib\nlib.option(proxy = 1)\n"),
        ("import lib\nlib.call(1, 2, c=3)\n", "import lib\nlib.call(1, b=2, c=3)\n"),
        ("import lib\nlib.call(1, 2 + 1, [3])\n", "import lib\nlib.call(1, b=2 + 1, c=[3])\n"),
        ("import lib\nlib.C().first(1)\n", "import lib\nlib.C().second(1)\n"),
        ("import lib\nc = lib.C()\nc.named(1, 2)\n", "import lib\nc = lib.C()\nc.named(1, b=2)\n"),
    ],
)
def test_what_is_changed(change, before, after):
    assert change(before) == after
    assert change.code == 0
    # What was changed is right now, so there is nothing left to do.
    assert change(after) == after
    assert "nothing that can be changed" in change.text


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("import lib\nlib.gone()\n", "no replacement is known for sure"),
        ("import lib\nlib.moved(1, 2)\n", "it is in another module now: lib.place.moved"),
        ("import lib\nlib.call(1, (2))\n", "an argument is in parentheses"),
        ("import lib\nlib.call(1, 2, (3))\n", "an argument is in parentheses"),
        ("import lib; from lib import moved\n", "it could not be changed safely"),
        ("# coding: latin-1\nimport lib\nlib.old\n", "the file is not in UTF-8"),
    ],
)
def test_what_is_left_to_a_person(change, code, reason):
    assert change(code) == code
    assert change.code == 1
    assert reason in change.text


def test_the_changes_are_only_shown_without_write(tmp_path, change, capsys):
    change("import lib\n")
    (tmp_path / "app.py").write_text("import lib\nlib.old(1)\nlib.gone()\n")
    assert cli.main(["migrate", "--path", str(tmp_path)]) == 1
    text = capsys.readouterr().out
    assert "-lib.old(1)\n+lib.new(1)\n" in text
    assert "app.py:2: lib.old -> lib.new; needs lib 2.0 or newer" in text
    assert "add --write" in text
    assert "lib.old" in (tmp_path / "app.py").read_text()
    cli.main(["migrate", "--path", str(tmp_path), "--format", "json"])
    found = json.loads(capsys.readouterr().out)
    assert not found["written"]
    assert [d["instead"] for d in found["done"]] == ["lib.new"]
    assert [d["symbol"] for d in found["by_hand"]] == ["lib.gone"]


def test_what_the_code_handles_itself_is_kept(change):
    code = "try:\n    from lib import new\nexcept ImportError:\n    from lib import old as new\n"
    assert change(code) == code


def test_notebooks_are_left_to_a_person(tmp_path, change, capsys):
    change("import lib\n")
    cells = [{"cell_type": "code", "source": "import lib\nlib.old(1)"}]
    book = json.dumps({"cells": cells, "metadata": {}})
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.ipynb").write_text(book)
    assert cli.main(["migrate", "--path", str(tmp_path), "--write"]) == 1
    assert "notebooks are not changed" in capsys.readouterr().out
    assert (tmp_path / "src" / "a.ipynb").read_text() == book


def test_code_outside_of_the_project_is_not_changed(tmp_path, change, capsys):
    other = tmp_path / "other"
    other.mkdir()
    file = other / "x.py"
    file.write_text("import lib\nlib.old(1)\n")
    change("x = 1\n")
    manifest = tmp_path / "pyproject.toml"
    root = tmp_path / "project"
    root.mkdir()
    text = manifest.read_text() + '\n[tool.depfloor]\nsource = ["../other"]\n'
    (root / "pyproject.toml").write_text(text)
    (root / "uv.lock").write_text((tmp_path / "uv.lock").read_text())
    assert cli.main(["migrate", "--path", str(root), "--write", "lib@2.0"]) == 2
    assert file.read_text() == "import lib\nlib.old(1)\n"


def test_comments_in_an_import_are_kept(change):
    code = "from lib import (moved,  # noqa: F401\n    other,  # keep\n)\nmoved(1, 2)\nother()\n"
    after = change(code)
    assert after == code


def test_a_run_that_checked_nothing_is_no_pass(tmp_path, change):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "a"\nversion = "0"\n')
    (tmp_path / "x.py").write_text("")
    assert cli.main(["migrate", "--path", str(tmp_path)]) == 2
    assert cli.main(["safe", "--path", str(tmp_path)]) == 2


def test_what_is_not_sure_is_listed(tmp_path, change, monkeypatch, capsys):
    new = {"lib/__init__.py": "def __getattr__(name): return eval(name)\n"}
    index = FakeIndex({"lib": {"1.0": {"lib/__init__.py": OLD}, "2.0": new}})
    change("x = 1\n")
    monkeypatch.setattr(cli, "Index", lambda url: index)
    (tmp_path / "app.py").write_text("import lib\nlib.old(1)\n")
    cli.main(["migrate", "--path", str(tmp_path)])
    assert "not sure whether these are still there, so look at them: lib.old" in (
        capsys.readouterr().out
    )


def test_what_the_version_in_use_does_not_have_yet(tmp_path, change, monkeypatch, capsys):
    both = OLD + "def new(x): pass\n"
    versions = {"1.0": OLD, "1.5": both, "2.0": NEW}
    index = FakeIndex({"lib": {v: {"lib/__init__.py": code} for v, code in versions.items()}})
    change("x = 1\n")
    monkeypatch.setattr(cli, "Index", lambda url: index)
    (tmp_path / "app.py").write_text("import lib\nlib.old(1)\n")
    cli.main(["migrate", "--path", str(tmp_path)])
    assert "works with both" not in capsys.readouterr().out
