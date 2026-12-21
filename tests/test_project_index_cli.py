import contextlib
import io
import json
import tarfile
import tracemalloc
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest
from conftest import make_wheel
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from depfloor import cli, index
from depfloor.api import ArchiveError, State, Symbol, read_sdist, read_wheel
from depfloor.check import Result
from depfloor.index import Index, PackageIndexError
from depfloor.metadata import ProjectError
from depfloor.project import Dependency, load_project
from depfloor.report import github

PYTHONS = ["3.12.99"]


def write(root: Path, body: str, name: str = "app") -> Path:
    (root / "pyproject.toml").write_text(f'[project]\nname = "{name}"\n{body}', encoding="utf-8")
    return root


def test_dependencies_are_merged_and_filtered(tmp_path):
    body = """requires-python = ">=3.10"
dependencies = ["A>=1", "gone>=1; python_version < '3.8'", "u @ https://example.com/u.whl"]
[project.optional-dependencies]
x = ["a>=2", "app[y]", "win>=1; sys_platform == 'win32'"]
"""
    project = load_project(write(tmp_path, body))
    assert [d.name for d in project.dependencies] == ["a", "win"]
    assert [str(s) for s in project.dependencies[0].specifiers] == [">=1", ">=1,>=2"]
    assert project.skipped == [("u", "direct URL requirement")]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ('dynamic = ["dependencies"]', "dynamic"),
        ('dependencies = ["???"]', "invalid requirement"),
        ('dependencies = "a"', "list of strings"),
        ('requires-python = "x"', "requires-python"),
        ("[tool.depfloor]\nignored = []", "unknown"),
        ('optional-dependencies = ["x"]', "must be a table"),
        ("dynamic = 3", "list of strings"),
        ('requires-python = "<3"', "no known Python"),
        ('[tool.depfloor]\nsource = ["nope"]', "does not exist"),
    ],
)
def test_bad_projects_have_clear_errors(tmp_path, body, message):
    with pytest.raises(ProjectError, match=message):
        load_project(write(tmp_path, body))


def specifiers(tmp_path, body: str) -> dict[str, set[str]]:
    project = load_project(write(tmp_path, body))
    return {d.name: {str(s) for s in d.specifiers} for d in project.dependencies}


def test_extras_are_installed_on_top_of_the_base_requirements(tmp_path):
    body = """dependencies = ["lib>=1,<3", "lib!=1.5"]
[project.optional-dependencies]
y = ["lib[y]>=2"]
"""
    base, extra = sorted(specifiers(tmp_path, body)["lib"], key=len)
    assert set(base.split(",")) == {">=1", "<3", "!=1.5"}
    assert set(extra.split(",")) == {">=1", "<3", "!=1.5", ">=2"}


def test_markers_for_other_machines_and_exact_pythons(tmp_path):
    body = """requires-python = "==3.11.4"
dependencies = [
  "a>=1; platform_machine == 'aarch64'",
  "b>=1; implementation_name == 'pypy'",
  "c>=1; python_version < '3.12'",
  "d>=1; python_version > '3.12'",
]
"""
    assert set(specifiers(tmp_path, body)) == {"a", "b", "c"}


def test_exclude_covers_whole_directories(tmp_path):
    for path in ["src/app/a.py", "src/app/vendor/x/y/b.py", "src/app/gen/c.py"]:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).touch()
    body = '[tool.depfloor]\nexclude = ["src/app/vendor/*", "src/app/gen"]'
    assert [p.name for p in load_project(write(tmp_path, body)).sources] == ["a.py"]


def test_source_discovery(tmp_path):
    for path in ["my_app/a.py", "my_app/.hidden/b.py", "tests/__init__.py", "my_app/gen/c.py"]:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).touch()
    body = '[tool.depfloor]\nexclude = ["my_app/gen/*"]'
    project = load_project(write(tmp_path, body, "my-app"))
    assert [p.name for p in project.sources] == ["a.py"]


# -- index ---------------------------------------------------------------


def entry(filename: str, **extra: object) -> dict:
    return {"filename": filename, "url": f"../{filename}", "hashes": {"sha256": "a" * 64}, **extra}


def serve(monkeypatch, body: bytes, headers: dict | None = None) -> None:
    monkeypatch.setattr(
        index, "_get", lambda *a: (body, headers or {}, "https://example.com/simple/lib/")
    )


def test_release_selection(monkeypatch, tmp_path):
    files = [
        entry("lib-1.0.tar.gz"),
        entry("lib-1.0-cp312-cp312-win_amd64.whl"),
        entry("lib-1.0-py3-none-any.whl"),
        entry("lib-1.1-py3-none-any.whl", yanked="broken"),
        entry("lib-1.2-py3-none-any.whl", **{"requires-python": "<3.8"}),
        entry("lib-2.0rc1-py3-none-any.whl"),
        entry("lib-0.9.tar.gz"),
        entry("lib-0.9.exe"),
        entry("lib-0.8.tar.gz", hashes={"sha256": "../../evil"}),
    ]
    serve(monkeypatch, json.dumps({"files": files}).encode())
    found = Index("https://example.com/simple", tmp_path).releases("lib", PYTHONS)
    assert list(found) == [Version("0.9"), Version("1.0"), Version("2.0rc1")]
    assert found[Version("1.0")].filename == "lib-1.0-py3-none-any.whl"
    assert found[Version("1.0")].url == "https://example.com/simple/lib-1.0-py3-none-any.whl"


@pytest.mark.parametrize(
    ("spec", "versions", "expected"),
    [
        (">=1", ["1.0", "2.0", "3.0b1"], ["1.0", "2.0"]),
        (">=0.1b0", ["0.1b0", "0.2b0"], ["0.1b0", "0.2b0"]),
        (">=0.1", ["0.1", "0.2b0"], ["0.1"]),
        (">=3.0b1", ["1.0", "3.0b1"], ["3.0b1"]),
    ],
)
def test_prereleases_are_allowed_when_an_installer_would(spec, versions, expected):
    dependency = Dependency("lib", [SpecifierSet(spec)], PYTHONS)
    assert dependency.allowed(map(Version, versions)) == list(map(Version, expected))


@pytest.mark.parametrize(
    ("filenames", "expected"),
    [
        (["lib-1-py2-none-any.whl", "lib-1-py3-none-any.whl"], "lib-1-py3-none-any.whl"),
        (["lib-1-py2-none-any.whl"], None),
        (["lib-1-cp36-cp36m-win_amd64.whl"], None),
        (["lib-1-cp36-cp36m-win_amd64.whl", "lib-1.tar.gz"], "lib-1-cp36-cp36m-win_amd64.whl"),
        (["lib-1-cp38-abi3-win_amd64.whl", "lib-1.tar.gz"], "lib-1-cp38-abi3-win_amd64.whl"),
        (["lib-1-py2.py3-none-any.whl"], "lib-1-py2.py3-none-any.whl"),
    ],
)
def test_only_installable_releases_count(monkeypatch, tmp_path, filenames, expected):
    serve(monkeypatch, json.dumps({"files": [entry(f) for f in filenames]}).encode())
    found = Index("https://example.com/simple", tmp_path).releases("lib", PYTHONS)
    assert [a.filename for a in found.values()] == ([expected] if expected else [])


def test_malformed_index_entries_are_skipped(monkeypatch, tmp_path):
    good = entry("lib-1-py3-none-any.whl")
    bad = [3, {}, {**good, "url": None}, {**good, "requires-python": 3}, {**good, "hashes": []}]
    serve(monkeypatch, json.dumps({"files": [*bad, good]}).encode())
    assert len(Index("https://example.com/simple", tmp_path).releases("lib", PYTHONS)) == 1


@pytest.mark.parametrize(
    ("url", "previous"),
    [
        ("ftp://example.com/x", None),
        ("http://example.com/x", "https://example.com/"),
        ("http://[x", None),
    ],
)
def test_unsafe_urls_and_redirects_are_refused(url, previous):
    with pytest.raises(PackageIndexError):
        index._check_url(url, previous)
    if previous:
        request = urllib.request.Request(previous)
        with pytest.raises(PackageIndexError):
            index._SafeRedirects().redirect_request(request, None, 302, "", {}, url)


def test_html_only_index_is_a_clear_error(monkeypatch, tmp_path):
    serve(monkeypatch, b"<html>")
    with pytest.raises(PackageIndexError, match="JSON simple API"):
        Index(cache=tmp_path).releases("lib", PYTHONS)


def test_tampered_download_and_cache_are_rejected(monkeypatch, tmp_path):
    archive = index.Archive("lib.whl", "https://example.com/lib.whl", "a" * 64, 3, True, True)
    (tmp_path / "archives").mkdir()
    (tmp_path / "archives" / ("a" * 64)).write_bytes(b"bad")
    serve(monkeypatch, b"bad")
    with pytest.raises(PackageIndexError, match="sha256 mismatch"):
        Index(cache=tmp_path).fetch(archive)


def test_listing_reads_only_the_end_of_a_wheel(monkeypatch, tmp_path):
    wheel = make_wheel({"big.py": "x" * 5000, "lib/__init__.py": ""})
    archive = index.Archive("lib.whl", "https://example.com/lib.whl", "b" * 64, 10**7, True, True)
    serve(monkeypatch, wheel[-300:], {"Content-Range": f"bytes x/{len(wheel)}"})
    assert Index(cache=tmp_path).listing(archive) == ["big.py", "lib/__init__.py"]
    # It cannot be verified, so it must not be stored.
    assert list(tmp_path.iterdir()) == []


def test_listing_is_optional(monkeypatch, tmp_path):
    archive = index.Archive("lib.whl", "https://example.com/lib.whl", "c" * 64, 10**7, True, True)
    wheel = make_wheel({"lib/__init__.py": ""})
    for body, headers in [(wheel, {}), (wheel[-30:], {"Content-Range": f"bytes x/{len(wheel)}"})]:
        serve(monkeypatch, body, headers)
        assert Index(cache=tmp_path).listing(archive) is None


@pytest.mark.parametrize(("code", "expected"), [(503, 3), (404, 1)])
def test_only_temporary_errors_are_retried(monkeypatch, code, expected):
    calls = []

    def fail(self, request, timeout):
        calls.append(request)
        raise urllib.error.HTTPError(request.full_url, code, "", {}, None)

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", fail)
    monkeypatch.setattr(index.time, "sleep", lambda seconds: None)
    with pytest.raises(PackageIndexError, match=f"HTTP {code}"):
        index._get("https://example.com/", 10)
    assert len(calls) == expected


def test_only_http_urls_are_opened():
    with pytest.raises(PackageIndexError, match="non-HTTP"):
        index._get("file:///etc/passwd", 10)


# -- archives ------------------------------------------------------------


def sdist(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, source in files.items():
            info = tarfile.TarInfo(f"lib-1/{name}")
            info.size = len(source)
            archive.addfile(info, io.BytesIO(source.encode()))
    return buffer.getvalue()


@pytest.mark.parametrize("prefix", ["", "src/"])
def test_sdist(prefix):
    files = {f"{prefix}lib/__init__.py": "a = 1", f"{prefix}lib/m.py": "a = 1"}
    package = read_sdist(sdist(files), "lib-1.tar.gz")
    assert package.state(Symbol(("lib",), ("a",))) is State.EXISTS
    assert package.state(Symbol(("lib", "m"), ("b",))) is State.MISSING
    # The build may generate modules.
    assert package.state(Symbol(("lib",), ("_version",))) is State.UNKNOWN
    assert package.state(Symbol(("lib", "_version"))) is State.UNKNOWN


def test_compiled_and_stub_only_modules_are_uncertain():
    files = {"lib/__init__.py": "", "lib/c.cp312-win_amd64.pyd": "", "lib/s.pyi": "a: int"}
    package = read_wheel(make_wheel(files))
    assert package.state(Symbol(("lib", "c"), ("x",))) is State.UNKNOWN
    assert package.state(Symbol(("lib", "s"), ("a",))) is State.EXISTS
    assert package.state(Symbol(("lib", "s"), ("b",))) is State.UNKNOWN


def test_wheel_data_directory_and_circular_imports():
    files = {
        "lib-1.data/purelib/lib/__init__.py": "from .a import *\nfrom .a import loop",
        "lib-1.data/purelib/lib/a.py": "from . import *\nfrom . import loop",
    }
    package = read_wheel(make_wheel(files))
    assert package.state(Symbol(("lib",), ("nope",))) is State.MISSING
    assert package.state(Symbol(("lib",), ("loop",), "x")) is State.UNKNOWN


def test_corrupt_archives():
    with pytest.raises(ArchiveError):
        read_wheel(b"nope")
    with pytest.raises(ArchiveError):
        read_sdist(b"nope", "lib-1.tar.gz")


def test_zip_with_a_lying_size_is_not_unpacked():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("lib/__init__.py", b"#" * 50_000_000)
    size = (50_000_000).to_bytes(4, "little")
    lying = buffer.getvalue().replace(size, (1).to_bytes(4, "little"))
    tracemalloc.start()
    try:
        with contextlib.suppress(ArchiveError):
            read_wheel(lying)
        assert tracemalloc.get_traced_memory()[1] < 5_000_000
    finally:
        tracemalloc.stop()


def test_tar_with_an_oversized_header_is_refused():
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz", format=tarfile.PAX_FORMAT) as archive:
        archive.addfile(tarfile.TarInfo("lib-1/" + "a" * 10_000_000))
    with pytest.raises(ArchiveError, match="oversized header"):
        read_sdist(buffer.getvalue(), "lib-1.tar.gz")


def test_deep_paths_are_refused():
    with pytest.raises(ArchiveError, match="too long"):
        read_wheel(make_wheel({"a/" * 2000 + "x.py": ""}))


def test_exponential_class_hierarchies_give_up_quickly():
    lines = ["class C0: ..."] + [f"class C{i}(C{i - 1}, C{i - 1}): ..." for i in range(1, 60)]
    package = read_wheel(make_wheel({"lib.py": "\n".join(lines)}))
    assert package.state(Symbol(("lib",), ("C59", "nope"))) is State.UNKNOWN
    recursive = read_wheel(make_wheel({"lib.py": "class A(A, A): ..."}))
    assert recursive.state(Symbol(("lib",), ("A", "nope"))) is State.UNKNOWN


def test_cyclic_reexports_do_not_crash():
    files = {
        "p/__init__.py": "",
        "p/m1.py": "from p.s1 import x",
        "p/s1.py": "from p.m2 import *",
        "p/m2.py": "from p.s2 import x",
        "p/s2.py": "from p.m1 import *",
    }
    symbol = Symbol(("p", "m1"), ("x",), "k")
    assert read_wheel(make_wheel(files)).state(symbol) is State.UNKNOWN


# -- command line --------------------------------------------------------


@pytest.fixture
def app(tmp_path, monkeypatch):
    from conftest import FakeIndex

    write(tmp_path, 'dependencies = ["lib>=1"]')
    (tmp_path / "app.py").write_text("import lib\nlib.g()\n", encoding="utf-8")
    versions = {"1.0": {"lib/__init__.py": ""}, "2.0": {"lib/__init__.py": "def g(): ..."}}
    monkeypatch.setattr(cli, "Index", lambda url: FakeIndex({"lib": versions}))
    return tmp_path


def test_text_output(app, capsys):
    assert cli.main([str(app)]) == 1
    out = capsys.readouterr().out
    assert "lib.g does not exist in lib 1.0, which `>=1` allows; added in 2.0" in out
    assert "app.py:2:1" in out
    assert "lib>=2.0" in out


def test_json_output(app, capsys):
    assert cli.main([str(app), "--format", "json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["suggested_floors"] == {"lib": "2.0"}
    assert data["findings"][0]["usages"] == [{"path": "app.py", "line": 2, "column": 1}]


def test_github_output(app, capsys):
    assert cli.main([str(app), "--format", "github"]) == 1
    assert "::error file=app.py,line=2,col=1," in capsys.readouterr().out


def test_clean_project_exits_zero(app):
    (app / "app.py").write_text("import lib\n", encoding="utf-8")
    assert cli.main([str(app)]) == 0


def test_unused_dependencies_are_not_a_failure(app, capsys):
    (app / "app.py").write_text("import json\n", encoding="utf-8")
    assert cli.main([str(app), "-v"]) == 0
    assert "not imported lib" in capsys.readouterr().out


def test_checking_nothing_is_not_a_pass(app):
    write(app, 'dependencies = ["lib"]')
    assert cli.main([str(app)]) == 2


def test_unparsable_source_is_not_a_pass(app, capsys):
    (app / "app.py").write_text("def (", encoding="utf-8")
    assert cli.main([str(app)]) == 2
    assert "failed app.py" in capsys.readouterr().out


def test_failed_downloads_are_not_a_pass(app, monkeypatch, capsys):
    def releases(self, name, pythons):
        raise PackageIndexError("HTTP 503")

    monkeypatch.setattr("conftest.FakeIndex.releases", releases)
    assert cli.main([str(app)]) == 2
    assert "failed lib: HTTP 503" in capsys.readouterr().out


def test_unexpected_errors_do_not_look_like_findings(app, monkeypatch):
    def crash(*args, **kwargs):
        raise RuntimeError("bug")

    monkeypatch.setattr(cli, "check", crash)
    assert cli.main([str(app)]) == 2


def test_names_cannot_inject_output(tmp_path):
    result = Result(unparsed=[(tmp_path / "a\n::warning::x\x1b[31m.py", "bad")])
    out = github(result, tmp_path).splitlines()
    assert out[0].startswith("::stop-commands::")
    assert out[-1] == out[0].replace("::stop-commands::", "::") + "::"
    assert "\x1b" not in "".join(out)
    assert not any(line.startswith("::warning") for line in out)


def test_missing_project(tmp_path, capsys):
    assert cli.main([str(tmp_path)]) == 2
    assert "no dependencies found" in capsys.readouterr().err
