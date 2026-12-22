"""Compare depfloor's answers with what Python itself says.

For each package below, take every symbol of it that real projects use, ask depfloor
whether the symbol exists in an old and in the newest release, then install both
releases and look the symbol up with getattr() and inspect.signature().

    uv run python benchmarks/accuracy.py

This installs and IMPORTS third-party packages, in virtualenvs under .benchmark/.
Run it from a short path on Windows. The first run downloads about 25 projects.
"""

from __future__ import annotations

import importlib
import inspect
import io
import json
import os
import subprocess
import sys
import tarfile
import urllib.request
import warnings
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

WORK = Path(os.environ.get("DEPFLOOR_BENCHMARK_DIR", ".benchmark")).resolve()

# Projects whose source provides realistic uses.
CORPUS = """anthropic==2.24.0 black==26.12.0 build==1.6.1 dask==2026.11.0 datasette==0.65.7
fastapi==0.168.4 flask-sqlalchemy==3.1.1 hatch==1.18.2 httpx==0.29.0 httpx-sse==0.4.3
huggingface-hub==2.8.0 instructor==1.18.0 jupyter-server==2.21.3 jupyterlab-server==2.29.0
litestar==2.25.0 mcp==2.4.0 nbconvert==7.18.0 openai==3.74.1 pydantic-settings==2.16.4
pytest-asyncio==1.5.0 rich-click==1.9.9 sphinx-autobuild==2025.8.25 sqlite-utils==4.4
starlette==1.11.2 textual==8.2.8 twine==7.0.0 typer==0.29.5 uvicorn==0.58.0
xarray==2026.12.0""".split()

# The old release to compare with the newest one.
PACKAGES = """rich==9.0.0 click==7.0 httpx==0.18.0 starlette==0.20.0 packaging==20.0
anyio==3.0.0 jinja2==2.11.0 pydantic==1.10.13 traitlets==4.3.3 jupyter-core==4.6.0
jupyter-client==6.0.0 nbformat==5.1.3 virtualenv==20.0.0 platformdirs==2.0.0 pathspec==0.9.0
tenacity==8.0.0 typing-extensions==4.0.0 attrs==20.1.0 requests==2.20.0 flask==2.0.0
sqlalchemy==1.4.0 pluggy==0.13.0 pytest==7.0.0""".split()


def truth(module: str, attrs: list[str], keyword: str | list | None) -> str:
    """Runs inside the virtualenv that has the release installed."""
    try:
        found = importlib.import_module(module)
    except ModuleNotFoundError as exc:
        return "missing" if exc.name and module.startswith(exc.name) else "untestable"
    except BaseException:
        return "untestable"
    path = module
    for position, attr in enumerate(attrs):
        if attr == "()":
            return truth_of_instance(found, attrs[position + 1 :], keyword)
        path += f".{attr}"
        try:
            found = getattr(found, attr)
        except AttributeError:
            try:
                found = importlib.import_module(path)
            except BaseException:
                return "missing"
        except BaseException:
            return "untestable"
    if keyword is None:
        return "exists"
    try:
        signature = inspect.signature(found)
        parameters = signature.parameters
    except BaseException:
        return "untestable"
    if isinstance(keyword, list):  # a whole call
        try:
            signature.bind(*[None] * keyword[0], **dict.fromkeys(keyword[1]))
        except TypeError:
            return "missing"
        return "exists"
    if keyword in parameters and parameters[keyword].kind.name != "POSITIONAL_ONLY":
        return "exists"
    variadic = any(p.kind.name == "VAR_KEYWORD" for p in parameters.values())
    return "untestable" if variadic else "missing"


def truth_of_instance(kind: object, attrs: list[str], keyword: str | list | None) -> str:
    """Only for classes that can be created without arguments, and one attribute."""
    attrs = [attr for attr in attrs if attr not in ("with", "async with")]
    if not isinstance(kind, type) or len(attrs) != 1 or keyword is not None:
        return "untestable"
    try:
        found = kind()
    except BaseException:
        # What the class has, its instances have. What it lacks, they may still have.
        return "exists" if hasattr(kind, attrs[0]) else "untestable"
    if type(found) is not kind:
        return "untestable"
    try:
        getattr(found, attrs[0])
    except AttributeError:
        return "missing"
    except BaseException:
        return "untestable"
    return "exists"


def answer_truth() -> None:
    warnings.simplefilter("ignore")
    rows = json.load(sys.stdin)
    print("\n" + json.dumps([truth(*row) for row in rows]))


def download(requirement: str) -> Path:
    name, version = requirement.split("==")
    target = WORK / "corpus" / f"{name}-{version}"
    if not target.exists():
        with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json") as response:
            files = json.load(response)["urls"]
        url = next(f["url"] for f in files if f["packagetype"] == "sdist")
        with urllib.request.urlopen(url) as response:
            data = response.read()
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            members = [m for m in archive if m.name.endswith(".py")]
            archive.extractall(target, members=members, filter="data")
    return target


def installed(name: str, version: str) -> Path:
    env = WORK / "envs" / f"{name}-{version}"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not (env / "ready").exists():
        subprocess.run(["uv", "venv", "-q", "--clear", str(env)], check=True)
        install = ["uv", "pip", "install", "-q", "--python", str(python)]
        subprocess.run([*install, f"{name}=={version}", "setuptools<80"], check=True)
        (env / "ready").touch()
    return python


def evaluate(requirement: str, symbols: set) -> tuple[str, Counter, list[str], list[str]]:
    from packaging.version import Version

    from depfloor.api import Call, State, read_sdist, read_wheel
    from depfloor.index import Index

    name, old = requirement.split("==")
    index = Index()
    python = ".".join(map(str, sys.version_info[:2])) + ".99"
    releases = index.releases(name, [python])
    versions = [Version(old), max(releases)]
    packages = []
    for version in versions:
        archive = releases[version]
        data = index.fetch(archive)
        packages.append(
            read_wheel(data) if archive.is_wheel else read_sdist(data, archive.filename)
        )
    top_level = packages[0].top_level | packages[1].top_level
    used = [s for s in symbols if s.module[0] in top_level]

    def question(symbol: Any) -> list:
        word = symbol.keyword
        if isinstance(word, Call):
            word = [word.positional, sorted(word.names)]
        return [".".join(symbol.module), symbol.attrs, word]

    query = json.dumps([question(s) for s in used])
    truths = []
    for version in versions:
        command = [str(installed(name, str(version))), "-I", __file__, "--truth"]
        done = subprocess.run(
            command, input=query, capture_output=True, text=True, timeout=120, cwd=WORK, check=True
        )
        truths.append(json.loads(done.stdout.splitlines()[-1]))

    score: Counter = Counter()
    wrong: list[str] = []
    missed: list[str] = []
    reported_paths = {
        (s.module + s.attrs)
        for s in used
        if s.keyword is None
        and {p.state(s).value for p in packages} == {State.EXISTS.value, State.MISSING.value}
    }
    for symbol, *actual in zip(used, *truths, strict=True):
        path = symbol.path
        answers = [p.state(symbol).value for p in packages]
        reported = {*answers} == {State.EXISTS.value, State.MISSING.value}
        if isinstance(symbol.keyword, Call):
            if "untestable" in actual or not (reported or actual[0] != actual[1]):
                continue
            right = answers == actual
            kind = ("confirmed" if right else "false") if reported else "missed"
            score[f"calls {kind}"] += 1
            if kind == "false":
                wrong.append(f"{name}: {symbol} {symbol.keyword} is {answers}, really {actual}")
            continue
        if "untestable" in actual:
            score["untestable"] += 1
        elif reported and answers == actual:
            score["confirmed"] += 1
        elif reported:
            score["false"] += 1
            wrong.append(f"{name}: {symbol} reported {answers}, really {actual}")
        elif actual[0] != actual[1] and any(
            path[:i] in reported_paths for i in range(1, len(path) + 1)
        ):
            score["part of a reported symbol"] += 1
        elif actual[0] != actual[1]:
            score["missed"] += 1
            missed.append(f"{name}: {symbol} answered {answers}, really {actual}")
        else:
            score["no change"] += 1
    return f"{name} {versions[0]} -> {versions[1]}", score, wrong, missed


def main() -> int:
    from depfloor.usage import find_usages

    (WORK / "corpus").mkdir(parents=True, exist_ok=True)
    symbols = set()
    with ThreadPoolExecutor(6) as pool:
        for project in pool.map(download, CORPUS):
            for path in project.rglob("*.py"):
                try:
                    symbols |= {u.symbol for u in find_usages(path) if not u.guarded}
                except (SyntaxError, ValueError):
                    continue
        results = list(pool.map(lambda r: evaluate(r, symbols), PACKAGES))
    total: Counter = Counter()
    for title, score, wrong, missed in results:
        print(f"{title:42} {dict(score)}")
        total += score
        for line in wrong:
            print(f"    FALSE {line}")
        for line in missed if "-v" in sys.argv else []:
            print(f"    missed {line}")
    print(f"\ntotal {dict(total)}")
    print(f"precision {total['confirmed'] / (total['confirmed'] + total['false']):.1%}")
    print(f"recall    {total['confirmed'] / (total['confirmed'] + total['missed']):.1%}")
    return 1 if total["false"] or total["calls false"] else 0


if __name__ == "__main__":
    if "--truth" in sys.argv:
        answer_truth()
    else:
        raise SystemExit(main())
