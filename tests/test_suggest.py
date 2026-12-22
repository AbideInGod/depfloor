import json

import pytest
from conftest import FakeIndex

from depfloor import cli, notes
from depfloor.check import check
from depfloor.index import PackageIndexError
from depfloor.project import load_project
from depfloor.suggest import advise
from depfloor.upgrade import Upgrade

BODY = "    x = open(1)\n    return x\n"


def suggested(tmp_path, old: str | dict, new: str | dict, code: str):
    """What the finding suggests, or None; fails if there is not exactly one finding."""
    versions = {
        v: files if isinstance(files, dict) else {"lib.py": files}
        for v, files in (("1.0", old), ("2.0", new))
    }
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "app"\nversion = "0"\ndependencies = ["lib<2"]\n'
    )
    (tmp_path / "app.py").write_text(code)
    index = FakeIndex({"lib": versions})
    result = check(load_project(tmp_path), index, upgrade=Upgrade())  # type: ignore[arg-type]
    advise(result)
    assert len(result.findings) == 1
    found = result.findings[0].instead
    return found and (found.text, found.is_sure)


OLD = "import warnings\ndef old():\n    warnings.warn('{}', DeprecationWarning)\n"


@pytest.mark.parametrize(
    ("note", "new", "expected"),
    [
        ("old is deprecated, use `new` instead", "def new(): pass", ("lib.new", True)),
        ("Use lib.new.", "def new(): pass", ("lib.new", True)),
        ("old() is gone. Use new() instead", "def new(): pass", ("lib.new", True)),
        # It does not exist, so it is not suggested.
        ("Use `new` instead", "x = 1", None),
        # Two are named, so it is not clear which one is meant.
        ("Use `new` or `newer`", "def new(): pass\ndef newer(): pass", None),
        ("old and `new` are deprecated", "def new(): pass", None),
    ],
)
def test_what_the_note_says(tmp_path, note, new, expected):
    assert suggested(tmp_path, OLD.format(note), new, "import lib\nlib.old()") == expected


def test_a_function_in_another_module(tmp_path):
    old = {"lib/__init__.py": "", "lib/a.py": "def parse(x): return x"}
    new = {"lib/__init__.py": "", "lib/a.py": "", "lib/b.py": "def parse(x): return x"}
    code = "from lib.a import parse"
    assert suggested(tmp_path, old, new, code) == ("lib.b.parse", True)
    new["lib/b.py"] = "def parse(x, y): return x"
    assert suggested(tmp_path, old, new, code) == ("lib.b.parse", False)
    new["lib/c.py"] = "def parse(z): return 1"
    assert suggested(tmp_path, old, new, code) is None


def test_a_module_in_another_place(tmp_path):
    old = {"lib/__init__.py": "", "lib/tools.py": "a = 1"}
    new = {"lib/__init__.py": "", "lib/inner/__init__.py": "", "lib/inner/tools.py": "a = 1"}
    code = "import lib.tools"
    assert suggested(tmp_path, old, new, code) == ("lib.inner.tools", False)


def test_the_same_code_with_another_name(tmp_path):
    old = f"def first():\n{BODY}def other(): pass"
    new = f"def second():\n    '''Described.'''\n{BODY}def other(): pass"
    assert suggested(tmp_path, old, new, "import lib\nlib.first()") == ("lib.second", True)


def test_a_similar_name_is_only_a_hint(tmp_path):
    old, new = "def get_item(): return 1", "def get_items(): return 2\ndef far(): pass"
    assert suggested(tmp_path, old, new, "import lib\nlib.get_item()") == ("lib.get_items", False)
    # A name that was there before is no replacement.
    assert suggested(tmp_path, f"{old}\n{new}", new, "import lib\nlib.get_item()") is None


def test_methods(tmp_path):
    old = f"class C:\n    def dict_(self):\n    {BODY.replace('    r', '        r')}"
    new = old.replace("dict_", "model_dump")
    code = "import lib\nlib.C().dict_()"
    assert suggested(tmp_path, old, new, code) == ("lib.C().model_dump", True)


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("a, proxies=None", "a, proxy=None", ("proxy=", True)),
        ("a, proxies=None", "a, proxy=1", ("proxy=", False)),
        ("a, proxies=None", "a, unlike=None", ("unlike=", False)),
        ("a, proxies=None", "a", None),
        ("a, proxies=None, b=1", "proxy, a, b=1", ("proxy=", False)),
    ],
)
def test_keywords(tmp_path, old, new, expected):
    code = "import lib\nlib.f(proxies=1)"
    found = suggested(tmp_path, f"def f({old}): pass", f"def f({new}): pass", code)
    assert found == expected


# -- release notes ---------------------------------------------------------

PYPI = json.dumps({"info": {"project_urls": {"Source": "https://github.com/me/lib.git"}}})
RELEASES = json.dumps(
    [
        {"tag_name": "v2.0", "body": "- Removed [`old`](https://x.example/1), use `new`\r\n- x"},
        {"tag_name": "other-1.5", "body": "old"},
    ]
)


def answers(**given: str):
    def fetch(url: str) -> bytes:
        for part, text in given.items():
            if part in url:
                return text.encode()
        raise PackageIndexError(f"HTTP 404 for {url}")

    return fetch


def test_what_the_release_notes_say():
    found = notes.Notes("python", answers(pypi=PYPI, releases=RELEASES))
    note = found.about("lib", "2.0", "old")
    assert note == notes.Note(
        "2.0", "https://github.com/me/lib/releases/tag/v2.0", ["Removed `old`, use `new`"]
    )
    # A name in another word does not count, and neither does another package's version.
    assert found.about("lib", "2.0", "ol").lines == []
    assert found.about("lib", "1.5", "old") is None


@pytest.mark.parametrize(
    "text",
    [
        "# Changes\n## [2.0] - 2024-01-01\n- `old` is gone, removed\n## 1.0\nold was removed\n",
        "2.0 (2024-01-01)\n----------------\n* `old` is gone, removed\n\n1.0\n---\n",
        "## lib v2.0\n- `old` is gone, removed\n",
        "2.0 - 2024-01-01\n====\n- `old` is gone, removed\n",
    ],
)
def test_a_list_of_changes(text):
    found = notes.Notes("python", answers(pypi=PYPI, CHANGELOG=text, releases="[]"))
    note = found.about("lib", "2.0", "old")
    assert note.lines == ["`old` is gone, removed"]
    assert note.url == "https://github.com/me/lib/blob/HEAD/CHANGELOG.md"


@pytest.mark.parametrize(
    ("language", "package", "answer", "expected"),
    [
        ("javascript", "x", {"repository": {"url": "git+https://github.com/a/b.git"}}, "a/b"),
        ("javascript", "x", {"repository": "github:a/b"}, "a/b"),
        ("javascript", "x", {"repository": "https://gitlab.example/a/b"}, None),
        ("rust", "x", {"crate": {"repository": "https://github.com/a/b/tree/main/x"}}, "a/b"),
        ("go", "github.com/a/b/v2", {}, "a/b"),
        ("python", "x", {"info": {"home_page": "https://github.com/sponsors/me"}}, None),
        ("python", "x", [], None),
        ("php", "x", {}, None),
    ],
)
def test_repositories(language, package, answer, expected):
    assert notes.repository(package, language, lambda url: json.dumps(answer).encode()) == expected


def test_the_notes_are_shown_only_if_asked_for(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "app"\nversion = "0"\ndependencies = ["lib"]\n'
    )
    (tmp_path / "app.py").write_text("import lib\nlib.old()")
    lib = {"1.0": {"lib.py": "def old(): pass"}, "2.0": {"lib.py": "def new(): pass"}}
    monkeypatch.setattr(cli, "Index", lambda url: FakeIndex({"lib": lib}))
    fetch = answers(pypi=PYPI, releases=RELEASES)
    monkeypatch.setattr(notes.add, "__defaults__", (fetch,))
    (tmp_path / "uv.lock").write_text('[[package]]\nname = "lib"\nversion = "1.0"\n')
    words = ["upgrade", "--path", str(tmp_path)]
    assert cli.main(words) == 1
    assert "says" not in capsys.readouterr().out
    assert cli.main([*words, "--notes"]) == 1
    assert 'lib 2.0 says: "Removed `old`, use `new`"' in capsys.readouterr().out
    monkeypatch.setattr(notes.add, "__defaults__", (answers(),))
    assert cli.main([*words, "--notes"]) == 1
    assert "no release notes of lib" in capsys.readouterr().out


def test_a_token_is_not_sent_to_another_server():
    from urllib.request import Request

    from depfloor.index import _SafeRedirects

    asked = Request("https://api.github.com/x", headers={"Authorization": "secret"})
    there = "https://other.example/x"
    found = _SafeRedirects().redirect_request(asked, None, 302, "", {}, there)
    assert not found.has_header("Authorization")
    there = "https://api.github.com/y"
    found = _SafeRedirects().redirect_request(asked, None, 302, "", {}, there)
    assert found.has_header("Authorization")
