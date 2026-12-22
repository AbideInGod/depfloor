from pathlib import Path

import pytest

from depfloor.report import text


def lib(*sources: str) -> dict:
    return {"lib": {f"{i}.0": {"lib/__init__.py": s} for i, s in enumerate(sources, 1)}}


def test_only_missing_in_between(run):
    packages = lib("def g(): ...", "", "", "def g(): ...")
    assert not run("import lib\nlib.g()", packages).findings
    result = run("import lib\nlib.g()", packages, between=True)
    (finding,) = result.findings
    assert (finding.kind, str(finding.broken), str(finding.works)) == ("gap", "2.0", "4.0")
    assert "lib.g does not exist in lib 2.0, 3.0, which `>=1` allows" in text(result, Path())


def test_only_there_in_between(run):
    result = run("import lib\nlib.g()", lib("", "def g(): ...", ""), between=True)
    (finding,) = result.findings
    assert (finding.kind, [str(v) for v in finding.where]) == ("passing", ["2.0"])
    assert "lib.g exists in lib 2.0, but neither in the oldest" in text(result, Path())


@pytest.mark.parametrize(
    ("code", "sources"),
    [
        ("import lib\nlib.g()", ("def g(): ...", "from x import *", "def g(): ...")),
        ("import lib\nlib.g()", ("", "", "")),
        ("import lib\nif hasattr(lib, 'g'): lib.g()", ("def g(): ...", "", "def g(): ...")),
    ],
)
def test_nothing_certain_in_between(run, code, sources):
    assert not run(code, lib(*sources), between=True).findings


def test_other_kinds_are_found_once(run):
    result = run("import lib\nlib.g()", lib("", "", "def g(): ..."), between=True)
    assert [f.kind for f in result.findings] == ["too-new"]


def test_releases_that_cannot_be_read_are_mentioned(run):
    packages = lib("def g(): ...", "", "def g(): ...")
    packages["lib"]["2.0"] = {f"lib/{'x' * 600}.py": ""}
    result = run("import lib\nlib.g()", packages, between=True)
    assert result.skipped == [("lib 2.0", "cannot be read")]


def test_one_release_of_each_minor_series_is_read(run):
    one = {"lib/__init__.py": ""}
    versions = ["1.0", "1.1", "1.1.1", "1.1.2", "1.2", "2.0"]
    result = run("import lib\nlib.g()", {"lib": dict.fromkeys(versions, one)}, between=True)
    assert [str(v) for v in result.between["lib"]] == ["1.1.2", "1.2"]
