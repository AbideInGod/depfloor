"""The commands that pick versions: safe, security and age."""

import json
from datetime import date
from pathlib import Path

import pytest
from conftest import FakeIndex
from packaging.version import Version

from depfloor import age, cli, security
from depfloor.index import Archive, PackageIndexError

LIB = {
    "1.0": {"lib.py": "def a(): pass\ndef b(): pass"},
    "1.5": {"lib.py": "def a(): pass\ndef b(): pass"},
    "2.0": {"lib.py": "def b(): pass"},
    "2.1": {"lib.py": "def b(): pass"},
}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "app"\nversion = "0"\ndependencies = ["lib>=1", "unused"]\n'
    )
    (tmp_path / "app.py").write_text("import lib\nlib.a()\nlib.b()\n")
    (tmp_path / "uv.lock").write_text(
        '[[package]]\nname = "lib"\nversion = "1.0"\n'
        '[[package]]\nname = "unused"\nversion = "1.0"\n'
    )
    unused = {"1.0": {"unused.py": ""}, "1.1": {"unused.py": ""}}
    monkeypatch.setattr(cli, "Index", lambda url: FakeIndex({"lib": LIB, "unused": unused}))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_the_newest_version_that_breaks_nothing(project, capsys):
    assert cli.main(["safe"]) == 1
    text = capsys.readouterr().out
    assert "lib 1.0 -> 1.5: as far as you can go; 2.0 breaks this:\n    lib.a (app.py:2)" in text
    (project / "app.py").write_text("import lib\nlib.b()\n")
    assert cli.main(["safe"]) == 0
    assert "lib 1.0 -> 2.1: the newest; has all that you use" in capsys.readouterr().out
    (project / "uv.lock").write_text('[[package]]\nname = "lib"\nversion = "1.5"\n')
    (project / "app.py").write_text("import lib\nlib.a()\n")
    assert cli.main(["safe", "lib", "--format", "json"]) == 1
    found = json.loads(capsys.readouterr().out)["versions"]
    assert found == [
        {
            "package": "lib", "current": "1.5", "safe": "1.5", "newest": "2.1",
            "breaks_at": "2.0", "unsure": 0,
        }
    ]  # fmt: skip


def test_a_version_in_between_that_lacks_something_is_not_safe(project, monkeypatch, capsys):
    versions = {**LIB, "1.9": {"lib.py": "def a(): pass"}}
    index = FakeIndex({"lib": versions, "unused": {"1.0": {"unused.py": ""}}})
    monkeypatch.setattr(cli, "Index", lambda url: index)
    cli.main(["safe"])
    assert "lib 1.0 -> 1.5: as far" in capsys.readouterr().out


# -- security --------------------------------------------------------------


def hole(name: str, *events: dict[str, str], package: str = "lib", **more: object) -> dict:
    ranges = [{"type": "ECOSYSTEM", "events": list(events)}]
    about = {"name": package, "ecosystem": "PyPI"}
    return {
        "id": name,
        "summary": "Bad",
        "affected": [{"package": about, "ranges": ranges}],
        **more,
    }


def known(monkeypatch, *entries: dict) -> None:
    def fetch(question):
        name = question["package"]["name"]
        mine = [e for e in entries if e["affected"][0]["package"]["name"] == name]
        return {"vulns": mine} if mine else {}

    monkeypatch.setattr(security.check, "__defaults__", (fetch,))


FROM_START = {"introduced": "0"}


def test_the_lowest_version_without_a_hole_that_breaks_nothing(project, monkeypatch, capsys):
    known(monkeypatch, hole("GHSA-1", FROM_START, {"fixed": "1.5"}, aliases=["CVE-1"]))
    assert cli.main(["security"]) == 1
    text = capsys.readouterr().out
    assert "lib 1.0 has 1 known security hole:\n    CVE-1: Bad" in text
    assert "=> 1.5 has none of them and has all that your code uses" in text
    assert "1 of 2 dependencies" in text


def test_if_every_version_without_a_hole_breaks_something(project, monkeypatch, capsys):
    known(monkeypatch, hole("GHSA-1", FROM_START, {"fixed": "2.0"}))
    assert cli.main(["security"]) == 1
    text = capsys.readouterr().out
    assert (
        "=> 2.0 has none of them, but lacks what your code uses:\n       lib.a (app.py:2)" in text
    )
    cli.main(["security", "--format", "json"])
    entry = json.loads(capsys.readouterr().out)["unsafe"][0]
    assert (entry["fixed_version"], entry["breaking_version"]) == (None, "2.0")
    assert entry["breaks"][0]["symbol"] == "lib.a"


def test_a_version_with_another_hole_is_no_way_out(project, monkeypatch, capsys):
    new = hole("GHSA-2", {"introduced": "1.2"}, {"last_affected": "1.7"})
    known(monkeypatch, hole("GHSA-1", FROM_START, {"fixed": "1.5"}), new)
    cli.main(["security"])
    assert "=> 2.0 has none of them, but lacks" in capsys.readouterr().out


def test_a_hole_without_a_fix(project, monkeypatch, capsys):
    known(monkeypatch, hole("GHSA-1", FROM_START))
    assert cli.main(["security"]) == 1
    assert "no release without a known hole was found" in capsys.readouterr().out


def test_no_holes(project, monkeypatch, capsys):
    withdrawn = hole("GHSA-1", FROM_START, withdrawn="2024-01-01T00:00:00Z")
    known(monkeypatch, withdrawn, hole("GHSA-2", {"introduced": "1.5"}))
    assert cli.main(["security"]) == 0
    assert "none of 2 dependencies with known security holes" in capsys.readouterr().out


def test_a_question_without_an_answer_is_no_pass(project, monkeypatch, capsys):
    def fetch(question):
        raise PackageIndexError("cannot fetch")

    monkeypatch.setattr(security.check, "__defaults__", (fetch,))
    assert cli.main(["security"]) == 2
    assert "not looked at lib: cannot fetch" in capsys.readouterr().out


def test_the_same_hole_from_two_databases_counts_once():
    entries = [
        hole("PYSEC-1", FROM_START, {"fixed": "2"}, aliases=["CVE-1"], summary=""),
        hole("GHSA-1", FROM_START, {"fixed": "2"}, aliases=["CVE-1"]),
    ]
    found = security.holes_of("lib", "python", lambda question: {"vulns": entries})
    assert [(h.name, h.summary) for h in found] == [("CVE-1", "Bad")]
    assert found[0].url == "https://osv.dev/vulnerability/GHSA-1"


@pytest.mark.parametrize(
    ("version", "events", "expected"),
    [
        ("1.0", [FROM_START], True),
        ("1.0", [{"introduced": "1.1"}], False),
        ("1.0", [FROM_START, {"fixed": "1.0"}], False),
        ("1.0", [FROM_START, {"last_affected": "1.0"}], True),
        ("1.1", [FROM_START, {"last_affected": "1.0"}], False),
        ("3.0", [FROM_START, {"fixed": "1.0"}, {"introduced": "2.0"}, {"fixed": "3.1"}], True),
        ("1.5", [FROM_START, {"fixed": "1.0"}, {"introduced": "2.0"}, {"fixed": "3.1"}], False),
        ("1.0", [FROM_START, {"fixed": "not a version"}], True),
    ],
)
def test_ranges_of_a_hole(version, events, expected):
    found = security.holes_of("lib", "python", lambda q: {"vulns": [hole("X", *events)]})
    assert security.is_affected(found[0], Version(version), Version) is expected


def test_versions_that_are_listed_and_later_pages():
    part = {"package": {"name": "Lib", "ecosystem": "PyPI"}, "versions": ["1.0"]}
    pages = [
        {"vulns": [{"id": "A", "affected": [part]}], "next_page_token": "x"},
        {"vulns": [{"id": "B", "affected": [part]}, "nonsense"]},
    ]
    found = security.holes_of("lib", "python", lambda question: pages.pop(0))
    assert [h.name for h in found] == ["A", "B"]
    assert security.is_affected(found[0], Version("1.0"), Version)
    assert not security.is_affected(found[0], Version("1.1"), Version)
    with pytest.raises(PackageIndexError):
        security.holes_of("lib", "python", lambda question: [])


# -- age -------------------------------------------------------------------


class Dated(FakeIndex):
    def releases(self, name, pythons):
        dates = {
            "1.0": "2020-01-01",
            "1.1": "2023-01-01",
            "1.2": "2024-05-01",
            "1.2.1": "2024-06-01",
        }
        return {
            Version(v): Archive(f"{name}.whl", "", "", 0, True, True, f"{day}T10:00:00.5Z")
            for v, day in dates.items()
        }


@pytest.mark.parametrize(
    ("declared", "months", "is_too_new", "newest"),
    [
        ("lib>=1.1", 12, False, "1.1"),
        ("lib>=1.2", 12, True, "1.1"),
        # The first release of the series counts, not the one with a fix.
        ("lib>=1.2.1", 7, False, "1.2"),
        ("lib>=1.0", 100, True, None),
    ],
)
def test_the_rule_about_age(tmp_path, monkeypatch, declared, months, is_too_new, newest):
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nname = "app"\nversion = "0"\ndependencies = ["{declared}"]\n'
    )
    monkeypatch.setattr(age, "Index", lambda url: Dated({}))
    found = age.check(tmp_path, "python", months, today=date(2024, 12, 31)).entries[0]
    assert found.is_too_new is is_too_new
    assert (str(found.newest) if found.newest else None) == newest


def test_the_age_command(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "app"\nversion = "0"\ndependencies = ["lib>=1.2"]\n'
        "[tool.depfloor]\nmin-age-months = 24\n"
    )
    monkeypatch.setattr(age, "Index", lambda url: Dated({}))
    today = date(2024, 12, 31)
    real = age.check
    monkeypatch.setattr(age, "check", lambda *given: real(*given, today=today))
    words = ["age", "--path", str(tmp_path)]
    assert cli.main(words) == 1
    text = capsys.readouterr().out
    assert "at least 24 months, so since 2022-12-31" in text
    assert "1.2 came out on 2024-05-01; the rule allows 1.0 (2020-01-01) or older" in text
    assert cli.main([*words, "--months", "1"]) == 0
    assert "fine; you may require up to 1.2" in capsys.readouterr().out
    assert cli.main([*words, "--months", "-1"]) == 2
    (tmp_path / "pyproject.toml").write_text("[tool.depfloor]\nmin-age-months = 'x'\n")
    assert cli.main(words) == 2


@pytest.mark.parametrize(
    ("day", "months", "expected"),
    [
        (date(2024, 3, 31), 1, date(2024, 2, 29)),
        (date(2024, 1, 15), 12, date(2023, 1, 15)),
        (date(2024, 1, 1), 1, date(2023, 12, 1)),
        (date(2024, 1, 1), 99999, date.min),
    ],
)
def test_months(day, months, expected):
    assert age.months_before(day, months) == expected


def test_dates_of_npm(tmp_path, monkeypatch):
    (tmp_path / "package.json").write_text('{"dependencies": {"lib": "^1.1.0"}}')
    body = {
        "versions": {"1.0.0": {}, "1.1.0": {}},
        "time": {"1.0.0": "2020-01-01T00:00:00.000Z", "1.1.0": "2024-12-01T00:00:00.000Z"},
    }
    monkeypatch.setattr(age, "get", lambda *given: (json.dumps(body).encode(), None, ""))
    found = age.check(tmp_path, "javascript", 12, today=date(2024, 12, 31)).entries[0]
    assert found.is_too_new
    assert str(found.newest) == "1.0.0"
