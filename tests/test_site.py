"""The website: its pages, its data, and the code that runs depfloor in a browser."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path
from types import ModuleType
from urllib.parse import urljoin
from xml.etree import ElementTree

import pytest
from conftest import make_wheel
from packaging.version import Version

ROOT = Path(__file__).parent.parent
SITE = ROOT / "site"
if not SITE.is_dir():
    pytest.skip("the source distribution has no website", allow_module_level=True)
BASE = "https://abideingod.github.io/depfloor/"


def _load_build() -> ModuleType:
    spec = importlib.util.spec_from_file_location("build_site", SITE / "build.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build = _load_build()
DATA = json.loads(build.RELEASES.read_text("utf-8"))


class Page(HTMLParser):
    def __init__(self, text: str) -> None:
        super().__init__()
        self.links: list[str] = []
        self.ids: list[str] = []
        self.meta: dict[str, str] = {}
        self.canonical = ""
        self.title = ""
        self.headings = 0
        self.inline = 0
        self._tag = ""
        self.feed(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = {name: value or "" for name, value in attrs}
        self._tag = tag
        self.headings += tag == "h1"
        self.inline += (
            tag == "style" or "style" in found or (tag == "script" and "src" not in found)
        )
        self.inline += any(name.startswith("on") for name in found)
        if tag == "meta":
            self.meta[found.get("name") or found.get("http-equiv", "")] = found.get("content", "")
        if tag == "link" and found["rel"] == "canonical":
            self.canonical = found["href"]
        self.links += [found[name] for name in ("href", "src") if name in found]
        if "id" in found:
            self.ids.append(found["id"])

    def handle_data(self, data: str) -> None:
        if self._tag == "title":
            self.title += data.strip()


@pytest.fixture(scope="module")
def pages(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Page]:
    folder = tmp_path_factory.mktemp("site")
    wheel = folder / "depfloor-1.0-py3-none-any.whl"
    wheel.write_bytes(b"wheel")
    output = folder / "out"
    build.build(output, wheel)
    found = {}
    for file in output.rglob("*"):
        path = file.relative_to(output).as_posix()
        if path.endswith("index.html"):
            found[path.removesuffix("index.html")] = Page(file.read_text("utf-8"))
        elif file.is_file():
            found[path] = Page(file.read_text("utf-8") if path == "404.html" else "")
    listed = ElementTree.parse(output / "sitemap.xml").findall("{*}url/{*}loc")  # noqa: S314
    assert sorted(str(e.text) for e in listed) == sorted(
        BASE + path for path in found if not path or path.endswith("/")
    )
    return found


def test_links_lead_somewhere(pages: dict[str, Page]) -> None:
    for path, page in pages.items():
        for link in page.links:
            target = urljoin(BASE + path, link).partition("#")[0].partition("?")[0]
            if target.startswith(BASE):
                assert target.removeprefix(BASE) in pages, (path, link)


def test_pages_can_be_found_and_are_strict(pages: dict[str, Page]) -> None:
    shown = {path: page for path, page in pages.items() if not path or path.endswith("/")}
    assert len({page.title for page in shown.values()}) == len(shown)
    for path, page in shown.items():
        assert page.canonical == BASE + path
        assert page.title and page.meta["description"] and page.headings == 1, path
        assert len(page.ids) == len(set(page.ids)), path
        policy = page.meta["Content-Security-Policy"]
        assert policy.startswith("default-src 'none'") and "unsafe-inline" not in policy
        assert "'unsafe-eval'" not in policy
        assert not page.inline, path


def test_every_answer_is_exact() -> None:
    names = json.loads(build.NAMES.read_text("utf-8"))
    for key, entry in DATA.items():
        assert key == f"{entry['ecosystem']}/{entry['package']}"
        slugs = [build.slug(a["name"]).lower() for a in entry["answers"]]
        assert len(slugs) == len(set(slugs)), key  # on Windows, too
        for answer in entry["answers"]:
            assert answer["name"] in names[entry["ecosystem"]][entry["package"]]
            last, first = Version(answer["last_without"]), Version(answer["first_with"])
            assert Version(entry["oldest"]) <= last < first <= Version(entry["newest"])


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ("mmee", 2),
        ("ummee", 3),  # The oldest releases often cannot be read.
        ("muee", None),
        ("mmeu", None),
        ("eeee", None),
        ("mmmm", None),
        ("mememe", None),  # removed and added again
        ("", None),
    ],
)
def test_first_with(states: str, expected: int | None) -> None:
    names = {"m": "missing", "e": "exists", "u": "unknown"}
    series = list(range(len(states)))
    assert build.first_with(lambda i: names[states[i]], series) == expected


def test_first_with_looks_between_minor_versions() -> None:
    states = ["missing"] * 6 + ["exists"] * 4
    assert build.first_with(states.__getitem__, [1, 9]) == 6
    states[5] = "unknown"
    assert build.first_with(states.__getitem__, [1, 9]) is None


def test_the_guide_needs_its_sections() -> None:
    readme = '<a name="a"></a><h2>A</h2>one<a name="b"></a><h2>B</h2>two'
    found = build.sections(readme)
    assert build.from_readme(found, "b") == "<h2>B</h2>two"
    assert build.from_readme(found, "?upgrade") == ""
    with pytest.raises(KeyError):
        build.from_readme(found, "c")
    with pytest.raises(KeyError):
        build.from_readme(found, "a/Something to unfold")


def test_build_does_not_empty_other_directories(tmp_path: Path) -> None:
    (tmp_path / "work.txt").write_text("mine")
    with pytest.raises(SystemExit):
        build.build(tmp_path, tmp_path / "any.whl")
    assert (tmp_path / "work.txt").exists()


def test_playground_may_reach_the_registries() -> None:
    # Every address in the code of a language that the playground offers.
    source = ROOT / "src" / "depfloor"
    files = [source / "index.py"]
    files += [source / name / "registry.py" for name in ("javascript", "golang", "csharp")]
    allowed = build.PLAYGROUND.split("connect-src")[1].split()
    for file in files:
        for address in re.findall(r'^[A-Z_]+ = "(https://[^"]+)"', file.read_text("utf-8"), re.M):
            assert any(address.startswith(start) for start in allowed), address


def test_packages_only_reach_the_page_as_text() -> None:
    script = (build.STATIC / "play.js").read_text("utf-8")
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\b", script)


# Stands in for what a browser gives to playground.py. The first argument is a directory with
# the answers, the second the source of playground.py, the third the arguments of run().
BROWSER = """
import json, sys, types
from pathlib import Path

answers = json.loads(Path(sys.argv[1]).read_text("utf-8"))

class Response(bytes):
    byteLength = property(len)
    def to_bytes(self):
        return bytes(self)

class Request:
    @classmethod
    def new(cls):
        return cls()
    def open(self, method, url, is_async):
        assert (method, is_async) == ("GET", False)
        self.responseURL = url
    def setRequestHeader(self, name, value):
        assert name != "Accept-Encoding"
    def getResponseHeader(self, name):
        return None
    def send(self):
        path = answers.get(self.responseURL)
        self.status = 200 if path else 404
        self.response = Response(Path(path).read_bytes() if path else b"")

js = types.ModuleType("js")
js.XMLHttpRequest, js.progress = Request, lambda text: None
ffi = types.ModuleType("pyodide.ffi")
ffi.JsException = OSError
sys.modules |= {"js": js, "pyodide": types.ModuleType("pyodide"), "pyodide.ffi": ffi}
source = Path(sys.argv[2]).read_text("utf-8")
here = Path(sys.argv[1]).parent
for name in ("cache", "project"):
    assert f'Path("/{name}")' in source
    source = source.replace(f'Path("/{name}")', f"Path({str(here / name)!r})")
scope = {}
exec(compile(source, "playground.py", "exec"), scope)
print(scope["run"](*json.loads(sys.argv[3])))
"""


def _run(tmp_path: Path, *arguments: str) -> dict[str, object]:
    index = "https://pypi.org/simple/lib/"
    files = []
    answers = {index: str(tmp_path / "index.json")}
    for version, source in {
        "1.0": "old = 1\n",
        "1.5": "old = new = 1\n",
        "2.0": "new = 1\n",
    }.items():
        name = f"lib-{version}-py3-none-any.whl"
        data = make_wheel({"lib/__init__.py": source})
        (tmp_path / name).write_bytes(data)
        url = f"https://files.pythonhosted.org/{name}"
        answers[url] = str(tmp_path / name)
        digest = hashlib.sha256(data).hexdigest()
        files.append({"filename": name, "url": url, "hashes": {"sha256": digest}})
    (tmp_path / "index.json").write_text(json.dumps({"files": files}))
    (tmp_path / "answers.json").write_text(json.dumps(answers))
    script = tmp_path / "browser.py"
    script.write_text(BROWSER, "utf-8")
    command = [sys.executable, str(script), str(tmp_path / "answers.json")]
    command += [str(build.STATIC / "playground.py"), json.dumps(arguments)]
    environment = os.environ | {"PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(ROOT / "src")}
    done = subprocess.run(command, capture_output=True, text=True, env=environment, check=False)
    assert done.returncode == 0, done.stderr
    answer: dict[str, object] = json.loads(done.stdout)
    return answer


@pytest.mark.parametrize(
    "manifest",
    [
        "lib>=1\n",
        '[project]\nname = "x"\nversion = "1"\ndependencies = ["lib>=1"]\n',
    ],
)
def test_playground_finds_what_is_missing(tmp_path: Path, manifest: str) -> None:
    code = "from lib import new, old\n"
    answer = _run(tmp_path, "python", "src/app.py", code, "pyproject.toml", manifest)
    assert answer["code"] == 1, answer
    data = answer["data"]
    assert isinstance(data, dict)
    found = {(f["symbol"], f["kind"], f["boundary_version"]) for f in data["findings"]}
    assert found == {("lib.new", "too-new", "1.5"), ("lib.old", "removed", "2.0")}
    # play.js shows the first line of each of these blocks with the finding.
    blocks = str(answer["text"]).split("\n\n")
    for finding, block in zip(data["findings"], blocks, strict=False):
        assert block.startswith(finding["symbol"])


def test_playground_does_not_pass_what_it_could_not_check(tmp_path: Path) -> None:
    arguments = ("python", "src/app.py", "import other\n", "pyproject.toml", "other>=1\n")
    answer = _run(tmp_path, *arguments)
    assert answer["code"] == 2 and "HTTP 404" in str(answer["text"])


def test_worker_pins_what_it_loads() -> None:
    script = (build.STATIC / "worker.js").read_text("utf-8")
    assert re.search(r"cdn\.jsdelivr\.net/pyodide/v\d+\.\d+\.\d+/full/", script)
    pins = re.findall(r'"sha(256|384)-([A-Za-z0-9+/=]+)"', script)
    assert len(pins) == 6
    for bits, digest in pins:
        assert len(base64.b64decode(digest, validate=True)) == int(bits) // 8
