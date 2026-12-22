import json
from pathlib import Path

import pytest
from conftest import FakeIndex, symbols
from packaging.version import Version

from depfloor import cli, history
from depfloor.check import check
from depfloor.metadata import ProjectError
from depfloor.project import load_project
from depfloor.upgrade import Upgrade, read_lock

LIB = {
    "1.0": {"lib.py": "def a(): pass"},
    "1.5": {"lib.py": "def a(): pass\ndef b(): pass"},
    "2.0": {"lib.py": "def b(): pass"},
    "2.1": {"lib.py": "def b(): pass"},
    "3.0rc1": {"lib.py": ""},
}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    write(tmp_path, '"lib>=1,<2"')
    index = FakeIndex({"lib": LIB})
    monkeypatch.setattr(cli, "Index", lambda url: index)
    monkeypatch.setattr(history, "Index", lambda url: index)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def write(folder: Path, dependencies: str, code: str = "import lib\nlib.a()\nlib.b()\n") -> None:
    folder.mkdir(exist_ok=True)
    (folder / "pyproject.toml").write_text(
        f'[project]\nname = "app"\nversion = "0"\ndependencies = [{dependencies}]\n'
    )
    (folder / "app.py").write_text(code)


def lock(folder: Path, version: str) -> None:
    (folder / "uv.lock").write_text(f'[[package]]\nname = "lib"\nversion = "{version}"\n')


def test_an_upgrade_is_compared_with_the_version_in_use(project, capsys):
    assert cli.main(["upgrade"]) == 1
    text = capsys.readouterr().out
    assert "lib.a no longer exists in lib 2.1; you use 1.5; removed in 2.0" in text
    assert "lib 1.5 -> 2.1: 1 problem" in text
    # The version without b is only at the other end of the range.
    assert "lib.b" not in text


@pytest.mark.parametrize(
    ("version", "target", "expected"),
    [
        ("1.0", "lib@1.5", "lib 1.0 -> 1.5: all that you use is still there"),
        ("1.0", "lib@2", "lib 1.0 -> 2.1: 1 problem"),
        ("1.0", "lib==2.0", "lib 1.0 -> 2.0: 1 problem"),
        ("1.0", "Lib@v2.0.0", "lib 1.0 -> 2.0: 1 problem"),
        ("1.5", "lib@1.0", "skipped lib: 1.0 is older than 1.5, which is in use"),
        ("9", "lib", "skipped lib: the locked version 9 is not available"),
        ("2.0", "lib", "lib 2.0 -> 2.1: all that"),  # The range is older than the lock file.
    ],
)
def test_locked_versions_and_targets(project, capsys, version, target, expected):
    lock(project, version)
    cli.main(["upgrade", target])
    assert expected in capsys.readouterr().out


def test_unknown_targets_are_errors(project, capsys):
    assert cli.main(["upgrade", "other"]) == 2
    assert "not a dependency" in capsys.readouterr().err
    assert cli.main(["upgrade", "lib@7"]) == 2
    assert "there is no release 7" in capsys.readouterr().out
    assert cli.main(["upgrade", "a b"]) == 2
    with pytest.raises(SystemExit):
        cli.main(["upgrade", "--language", "typescript"])


def test_a_target_that_does_not_exist_is_no_pass(project, monkeypatch):
    names = {"1.0": {"lib.py": ""}}
    index = FakeIndex({"lib": names, "other": {"1.0": {"other.py": ""}}})
    monkeypatch.setattr(cli, "Index", lambda url: index)
    write(project, '"lib>=1", "other>=1"', "import lib, other\n")
    assert cli.main(["upgrade", "other"]) == 0
    assert cli.main(["upgrade", "lib@99", "other"]) == 2


def test_versions_that_are_one_number():
    known = [Version("306"), Version("312")]
    assert Upgrade.parse(["big@312"]).choose("big", known[:1], known) == known


def test_dependencies_without_a_floor_can_be_upgraded(project, capsys):
    write(project, '"lib<2"')
    assert cli.main(["upgrade", "--format", "json"]) == 1
    found = json.loads(capsys.readouterr().out)
    assert found["upgrade"] is True
    assert found["checked"] == [{"package": "lib", "floor": "1.5", "newest": "2.1"}]


def test_another_package_may_have_the_name(tmp_path):
    write(tmp_path, '"one>=1,<2", "two>=1"', "import space.a\n")
    index = FakeIndex(
        {
            "one": {"1.0": {"space/a.py": "", "space/b.py": ""}, "2.0": {"space/b.py": ""}},
            "two": {"1.0": {"space/a.py": ""}},
        }
    )
    result = check(load_project(tmp_path), index, upgrade=Upgrade.parse(["one"]))
    assert not symbols(result)
    assert [name for name, _, _ in result.checked] == ["one"]


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("poetry.lock", '[[package]]\nname = "Lib"\nversion = "1.2"\n'),
        ("package-lock.json", {"packages": {"": {}, "node_modules/lib": {"version": "1.2"},
                               "node_modules/x/node_modules/lib": {"version": "9"}}}),
        ("package-lock.json", {"dependencies": {"lib": {"version": "1.2"}}}),
        ("composer.lock", {"packages": [{"name": "lib", "version": "1.2"}]}),
        ("Cargo.lock", '[[package]]\nname = "lib"\nversion = "1.2"\n'),
    ],
)  # fmt: skip
def test_lock_files(tmp_path, name, content):
    text = content if isinstance(content, str) else json.dumps(content)
    (tmp_path / name).write_text(text)
    (tmp_path / "member").mkdir()
    (tmp_path / ".git").mkdir()
    (tmp_path / "Pipfile.lock").write_text("{}")
    language = {"composer.lock": "php", "Cargo.lock": "rust", "poetry.lock": "python"}
    shown, locked = read_lock(tmp_path / "member", language.get(name, "javascript"))
    assert shown.endswith(f"/{name}")
    assert locked == {"lib": ["1.2"]}


def test_a_workspace_can_have_its_own_copy(tmp_path):
    packages = {"node_modules/lib": {"version": "1.0"}}
    packages["packages/a/node_modules/lib"] = {"version": "2.0"}
    (tmp_path / "package-lock.json").write_text(json.dumps({"packages": packages}))
    (tmp_path / ".git").mkdir()
    for name, version in (("a", "2.0"), ("b", "1.0")):
        (tmp_path / "packages" / name).mkdir(parents=True)
        assert read_lock(tmp_path / "packages" / name, "javascript")[1] == {"lib": [version]}


def test_the_lock_file_of_dart(tmp_path):
    text = 'packages:\n  lib:\n    dependency: "direct main"\n    source: hosted\n'
    text += '    version: "1.2.0"\n'
    (tmp_path / "pubspec.lock").write_text(text)
    assert read_lock(tmp_path, "dart") == ("pubspec.lock", {"lib": ["1.2.0"]})


def test_only_lock_files_of_the_language_count(tmp_path):
    lock(tmp_path, "1.0")
    assert read_lock(tmp_path, "javascript") == ("", {})


def test_strange_versions_in_lock_files_take_no_time():
    found = Upgrade({}, {"lib": ["1" + ".0" * 90 + ".1"]})
    with pytest.raises(ValueError, match="not available"):
        found.choose("lib", [Version("1.0")], [Version("1.0")])


@pytest.mark.parametrize("text", ["[", "[[package]]\nname = 1", 'package = "x"', "package = [1]"])
def test_strange_lock_files(tmp_path, text):
    (tmp_path / "uv.lock").write_text(text)
    try:
        assert read_lock(tmp_path, "python") == ("uv.lock", {})
    except ProjectError as exc:
        assert "uv.lock cannot be read" in str(exc)


def test_a_repository_ends_the_search_for_a_lock_file(tmp_path):
    (tmp_path / "uv.lock").write_text('[[package]]\nname = "lib"\nversion = "1.2"\n')
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    assert read_lock(tmp_path / "repo", "python") == ("", {})


@pytest.mark.parametrize(
    ("name", "code", "expected"),
    [
        ("lib.b", 0, "lib.b was added in 1.5 (1.0 does not have it); lib 2.1 has it [PyPI]"),
        ("b", 0, "lib.b was added in 1.5"),
        ("a", 0, "lib.a was removed in 2.0 (1.5 still had it)"),
        ("lib", 0, "lib is in lib since 1.0 or earlier"),
        ("lib.no", 1, "lib.no is neither in lib 1.0 nor in 2.1"),
        ("a b", 2, ""),
    ],
)
def test_when(project, capsys, name, code, expected):
    assert cli.main(["when", "lib", name, "--language", "python"]) == code
    assert expected in capsys.readouterr().out


def test_when_something_was_there_for_a_while(monkeypatch):
    names = {"1.0": "", "1.1": "x = 1", "1.2": "x = 1", "1.3": "", "1.4": ""}
    index = FakeIndex({"lib": {v: {"lib.py": text} for v, text in names.items()}})
    monkeypatch.setattr(history, "Index", lambda url: index)
    answer = history.when("lib", "lib.x", "python")
    assert answer.kind == "brief"
    assert (answer.added, answer.removed) == (Version("1.1"), Version("1.3"))


@pytest.mark.parametrize(
    ("old", "new", "kind"),
    [
        ("class C:\n def __init__(self): self.x = 1",) * 2 + ("always",),
        ("class C:\n x = 1", "class C:\n def __init__(self): self.x = 1", "always"),
        ("class C:\n pass", "class C:\n def __init__(self): self.x = 1", "added"),
        ("class C:\n pass", "class C:\n pass", "never"),
    ],
)
def test_when_for_what_methods_set(monkeypatch, old, new, kind):
    index = FakeIndex({"lib": {"1.0": {"lib.py": old}, "2.0": {"lib.py": new}}})
    monkeypatch.setattr(history, "Index", lambda url: index)
    assert history.when("lib", "lib.C.x", "python").kind == kind


def test_when_does_not_hide_a_gap(project, monkeypatch, capsys):
    unclear = "def __getattr__(name): return other(name)"
    names = {"1.0": "", **{f"1.{i}": unclear for i in range(1, 40)}, "2.0": "x = 1"}
    index = FakeIndex({"lib": {v: {"lib.py": text} for v, text in names.items()}})
    monkeypatch.setattr(history, "Index", lambda url: index)
    assert cli.main(["when", "lib", "x", "--language", "python"]) == 0
    assert "added after 1.0, in 2.0 or earlier" in capsys.readouterr().out


def test_every_project_below_a_directory(project, capsys):
    write(project / "sub", '"lib>=1.5,<2"')
    write(project / "node_modules", '"lib>=1"')
    (project / "tools").mkdir()
    (project / "tools" / "pyproject.toml").write_text("[tool.x]\n")
    assert cli.main(["--all"]) == 1
    text = capsys.readouterr().out
    assert "== this directory (python)" in text
    assert "== sub (python)\nno problems found" in text
    assert "2 projects checked, 1 problem found" in text
    assert cli.main(["--all", "--format", "json"]) == 1
    found = json.loads(capsys.readouterr().out)["projects"]
    assert [entry["path"] for entry in found] == [".", "sub"]
    assert cli.main(["--all", str(project / "tools")]) == 2
    assert "found nothing to check" in capsys.readouterr().err


def test_a_broken_project_does_not_stop_the_others(project, capsys):
    (project / "bad").mkdir()
    (project / "bad" / "pyproject.toml").write_text("[project")
    write(project, '"lib>=1.5,<2"')
    assert cli.main(["--all"]) == 2
    text = capsys.readouterr().out
    assert "== bad (python)" in text and "1 could not be checked completely" in text


def test_paths_for_github_begin_at_the_repository(project, capsys):
    write(project / "sub", '"lib>=1,<2"')
    assert cli.main(["sub", "--format", "github"]) == 1
    assert "::error file=sub/app.py,line=3" in capsys.readouterr().out


def test_only_new_problems_count(project, capsys):
    assert cli.main(["--save-baseline", "known.json"]) == 0
    assert "saved 1 known problem in" in capsys.readouterr().out
    assert cli.main(["--baseline", "known.json"]) == 0
    assert "no new problems found, 1 known" in capsys.readouterr().out
    # The same problem in the same file is known, whatever the line.
    (project / "app.py").write_text("\n\nimport lib\nlib.b()\n")
    assert cli.main(["--baseline", "known.json"]) == 0
    (project / "app.py").unlink()
    write(project / "app", '"lib>=1"')
    (project / "app" / "__init__.py").write_text("import lib\nlib.b()\n")
    assert cli.main(["--baseline", "known.json"]) == 1


def test_another_problem_with_the_same_function_is_new(project, monkeypatch):
    versions = {"1.0": {"lib.py": "def f(a): pass"}, "2.0": {"lib.py": "def f(a, b, *, c=1): pass"}}
    index = FakeIndex({"lib": versions})
    monkeypatch.setattr(cli, "Index", lambda url: index)
    write(project, '"lib>=1"', "import lib\nlib.f(1, 2)\n")
    assert cli.main(["--save-baseline", "known.json"]) == 0
    assert cli.main(["--baseline", "known.json"]) == 0
    write(project, '"lib>=1"', "import lib\nlib.f(1, 2)\nlib.f(1)\n")
    assert cli.main(["--baseline", "known.json"]) == 1


def test_a_baseline_of_nothing_is_no_pass(project, capsys):
    write(project, '"lib"')
    assert cli.main(["--save-baseline", "known.json"]) == 2
    assert cli.main(["--save-baseline", "no/where.json"]) == 2
    assert "internal" not in capsys.readouterr().err


@pytest.mark.parametrize("text", [None, "", "[]", '{"version": 2, "known": []}', "[" * 9999])
def test_an_unreadable_baseline_is_an_error(project, capsys, text):
    if text is not None:
        (project / "known.json").write_text(text)
    assert cli.main(["--baseline", "known.json"]) == 2
    assert "known.json" in capsys.readouterr().err
