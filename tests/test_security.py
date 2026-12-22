"""Small packages and projects that once took minutes, or gigabytes, or showed a secret."""

import io
import os
import tarfile
import time
import tracemalloc
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from depfloor import api, lolcode
from depfloor.api import ArchiveError, Compiled, Package, State, Symbol, read_compiled, read_tar
from depfloor.check import Loaded
from depfloor.cli import main
from depfloor.files import read_inside, read_source
from depfloor.golang.module import GoModule
from depfloor.golang.registry import MAX_QUESTIONS, GoRegistry
from depfloor.index import PackageIndexError, _receive
from depfloor.javascript.tokens import TokenCache, tokenize
from depfloor.metadata import poetry_versions
from depfloor.pinned import Name
from depfloor.project import ProjectError, find_sources
from depfloor.report import printable
from depfloor.usage import find_usages


def seconds(action: Callable[[], Any]) -> float:
    start = time.perf_counter()
    action()
    return time.perf_counter() - start


def link(path: Path, target: Path) -> None:
    try:
        path.symlink_to(target)
    except OSError:
        pytest.skip("links need more rights on Windows")


def test_a_module_with_too_many_tokens_is_not_parsed() -> None:
    package = Package({"lib/__init__.py": b"x = (" + b"a," * 500_000 + b")\n"})
    tracemalloc.start()
    assert package.state(Symbol(("lib",), ("y",))) is State.UNKNOWN
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 50_000_000


def test_long_strings_and_comments_are_no_problem() -> None:
    text = b'"""' + b"a, " * 500_000 + b'"""\n#' + b"a, " * 100_000 + b"\nz = '" + b"a, " * 100_000
    package = Package({"lib/__init__.py": text + b"'\n"})
    assert package.state(Symbol(("lib",), ("z",))) is State.EXISTS
    assert package.state(Symbol(("lib",), ("y",))) is State.MISSING


@pytest.mark.parametrize(
    "text", [b"'" + b"\\'" * 200_000, b"'''" + b'"' * 200_001, b"'\n" * 99_999]
)
def test_counting_tokens_takes_linear_time(text: bytes) -> None:
    assert seconds(lambda: api.count_tokens(text)) < 3


def test_many_namespaces() -> None:
    source = b"".join(b"x%d = locals()\n" % i for i in range(3000))
    package = Package({"lib.py": source})
    assert seconds(lambda: package.state(Symbol(("lib",), ("y",)))) < 5


def test_classes_that_have_the_same_base_twice() -> None:
    body = "".join(f"    x{i} = 1\n" for i in range(4000))
    classes = "".join(f"class A{i}(A{i - 1}, A{i - 1}): pass\n" for i in range(1, 13))
    package = Package({"lib.py": f"class A0:\n{body}{classes}".encode()})
    assert seconds(lambda: package.state(Symbol(("lib",), ("A12", "y")))) < 5


def test_words_of_a_compiled_module_are_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    data = b"PyInit_lib\0" + b"\0".join(b"word%d" % i for i in range(100))
    assert isinstance(read_compiled("lib.so", data), Compiled)
    monkeypatch.setattr(api, "MAX_WORDS", 50)
    assert read_compiled("lib.so", data) is None


def test_a_zip_with_too_many_entries_is_not_opened(monkeypatch: pytest.MonkeyPatch) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for number in range(30):
            archive.writestr(f"{number}.txt", "")
    api.read_zip(buffer.getvalue(), (".py",))
    monkeypatch.setattr(api, "MAX_FILES", 10)
    with pytest.raises(ArchiveError, match="too many files"):
        api.read_zip(buffer.getvalue(), (".py",))


def test_global_headers_of_a_tar_are_limited() -> None:
    buffer = io.BytesIO()
    headers = {f"key{i}": "x" for i in range(3000)}
    with tarfile.open(fileobj=buffer, mode="w:gz", pax_headers=headers) as archive:
        archive.addfile(tarfile.TarInfo("a/b.py"))
    with pytest.raises(ArchiveError, match="too many"):
        read_tar(buffer.getvalue())


def test_chained_headers_of_a_tar() -> None:
    header = tarfile.TarInfo("././@LongLink")
    header.type, header.size = tarfile.GNUTYPE_LONGNAME, 1
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        archive.fileobj.write((header.tobuf() + b"a" + bytes(511)) * 3000)  # type: ignore[union-attr]
    with pytest.raises(ArchiveError, match="unreadable"):
        read_tar(buffer.getvalue())


def test_errors_do_not_quote_an_archive() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a.py", "x = 1")
    with pytest.raises(ArchiveError) as caught:
        api.read_zip(buffer.getvalue().replace(b"a.py", b"RUN!", 1), (".py",))
    assert "RUN!" not in str(caught.value)


def test_old_packages_are_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    class Sized(Loaded[int, Package]):
        versions = [1, 2, 3, 4, 5]
        loads = 0

        def load(self, version: int) -> Package:
            self.loads += 1
            return Package({"a.py": bytes(100)})

    monkeypatch.setattr("depfloor.check.MAX_KEPT", 300)
    releases = Sized()
    for version in (1, 5, 2, 3, 4):
        releases.package(version)
    assert set(releases._packages) == {1, 5, 4}
    releases.package(1)
    assert releases.loads == 5


def test_a_slow_server_is_given_up() -> None:
    class Slow(io.BytesIO):
        length = 100

        def read1(self, size: int | None = -1) -> bytes:
            return b"x"

    with pytest.raises(ValueError, match="too long"):
        _receive(Slow(), 100, time.monotonic() - 1)


def test_an_incomplete_download_is_an_error() -> None:
    body = io.BytesIO(b"abc")
    body.length = 5  # type: ignore[attr-defined]
    with pytest.raises(OSError, match="early"):
        _receive(body, 100, time.monotonic() + 9)


def test_no_password_in_messages() -> None:
    error = PackageIndexError("https://bob:S3cret@host/simple/a/: HTTP 500")
    assert str(error) == "https://host/simple/a/: HTTP 500"


def test_a_message_does_not_quote_setup_cfg(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "setup.cfg").write_text("HOME=/root\0AWS_SECRET=abc123\n")
    assert main([str(tmp_path)]) == 2
    error = capsys.readouterr().err
    assert "line 1" in error
    assert "abc123" not in error


@pytest.mark.parametrize("name", ["pyproject.toml", "setup.cfg", "setup.py", "go.mod"])
def test_links_out_of_the_project(name: str, tmp_path: Path) -> None:
    (tmp_path / "secret").write_text("x")
    root = tmp_path / "project"
    root.mkdir()
    link(root / name, tmp_path / "secret")
    with pytest.raises(OSError, match="outside of the project"):
        read_inside(root, name)
    assert main([str(root)]) == 2


def test_only_regular_files_are_read(tmp_path: Path) -> None:
    with pytest.raises(OSError, match="not a regular file"):
        read_source(tmp_path)
    if os.name == "posix":
        with pytest.raises(OSError, match="not a regular file"):
            read_source(Path("/dev/zero"))
    (tmp_path / "a").write_bytes(bytes(100))
    with pytest.raises(OSError, match="larger"):
        read_source(tmp_path / "a", 99)


def test_sources_outside_of_the_project_are_python(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (tmp_path / "secret.txt").write_text("x")
    (tmp_path / "shared.py").write_text("x")
    assert find_sources(root, "a", ["../shared.py"], [])[0]
    with pytest.raises(ProjectError, match="outside"):
        find_sources(root, "a", ["../secret.txt"], [])


def test_linked_sources(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x")
    (tmp_path / "secret.py").write_text("x")
    link(root / "src" / "b.py", tmp_path / "secret.py")
    link(root / "src" / "c.py", root / "src" / "a.py")
    assert [f.name for f in find_sources(root, "a", [], [])[0]] == ["a.py", "c.py"]


def test_large_sources_of_the_project(tmp_path: Path) -> None:
    path = tmp_path / "a.py"
    path.write_text("x = (" + "a," * 600_000 + ")")
    with pytest.raises(ValueError, match="too large"):
        find_usages(path)


@pytest.mark.parametrize("text", ["::error::x", "  ::error::x", "a ##[error]x"])
def test_no_commands_for_github(text: str) -> None:
    shown = printable(text)
    assert not shown.lstrip().startswith("::")
    assert "##[" not in shown


def test_spaces_in_a_constraint() -> None:
    assert seconds(lambda: poetry_versions("^1.0" + " " * 100_000 + "x")) < 2


def test_go_asks_about_a_limited_number_of_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = []

    def refuse(address: str, *_: Any) -> Any:
        asked.append(address)
        raise PackageIndexError("HTTP 404")

    monkeypatch.setattr("depfloor.golang.registry.get", refuse)
    module = GoModule("example.com/a", {"a.go": b"package a"}, GoRegistry().is_module)
    states = {
        module.state(Name(f"example.com/a/{n}/" + "/".join("b" * 50), "X")) for n in range(20)
    }
    assert states == {State.MISSING, State.UNKNOWN}
    assert len(asked) <= 2 * MAX_QUESTIONS


def test_go_proxies_do_not_share_downloads(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from depfloor.golang.version import GoVersion

    monkeypatch.setattr("depfloor.golang.registry.get", lambda a, *_: (b"PK" + a.encode(), {}, a))
    version = GoVersion.parse("v1.0.0")
    first = GoRegistry("https://one.example", tmp_path).fetch("a.example/b", version)
    assert GoRegistry("https://two.example", tmp_path).fetch("a.example/b", version) != first


@pytest.mark.parametrize(
    "text", ["OBTW\n" * 20_000, '":' * 40_000, "\n" * 40_000, "I HAS A x\n" * 9999]
)
def test_long_lolcode(text: str, tmp_path: Path) -> None:
    (tmp_path / "a.lol").write_text("HAI 1.2\n" + text)
    assert seconds(lambda: lolcode.check(tmp_path)) < 3


def test_several_packages_share_tokens_at_the_same_time() -> None:
    cache = TokenCache(30)
    tokens = tokenize("a; b; c;")

    def use(number: int) -> None:
        for step in range(3000):
            key = (step % 7, "a.js")
            if cache.get(key) is None:
                cache.add(key, tokens)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(use, range(8)))
    assert cache.size == sum(map(len, cache.files.values())) <= 30
