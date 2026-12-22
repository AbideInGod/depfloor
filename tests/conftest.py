from __future__ import annotations

import hashlib
import io
import os
import zipfile
from pathlib import Path

import pytest
from packaging.version import Version

from depfloor.check import Result, check
from depfloor.index import Archive
from depfloor.project import load_project


def make_wheel(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, source in files.items():
            archive.writestr(name, source)
    return buffer.getvalue()


class FakeIndex:
    """Serves wheels built from ``{package: {version: {path: source}}}``."""

    def __init__(self, packages: dict[str, dict[str, dict[str, str]]]) -> None:
        self.data: dict[str, bytes] = {}
        self.archives: dict[str, dict[Version, Archive]] = {}
        for name, versions in packages.items():
            for version, files in versions.items():
                wheel = make_wheel(files)
                digest = hashlib.sha256(wheel).hexdigest()
                self.data[digest] = wheel
                archive = Archive(f"{name}.whl", "", digest, len(wheel), True, True)
                self.archives.setdefault(name, {})[Version(version)] = archive

    def releases(self, name: str, pythons: list[str]) -> dict[Version, Archive]:
        return dict(sorted(self.archives.get(name, {}).items()))

    def listing(self, archive: Archive) -> None:
        return None

    def fetch(self, archive: Archive) -> bytes:
        return self.data[archive.sha256]


@pytest.fixture
def run(tmp_path: Path):
    """Check ``code`` against a fake index and return the result."""

    def runner(
        code: str,
        packages: dict[str, dict[str, dict[str, str]]],
        dependencies: str = '"lib>=1"',
        extra: str = "",
        between: bool = False,
    ) -> Result:
        (tmp_path / "pyproject.toml").write_text(
            f'[project]\nname = "app"\nversion = "0"\nrequires-python = ">=3.10"\n'
            f"dependencies = [{dependencies}]\n{extra}",
            encoding="utf-8",
        )
        (tmp_path / "app.py").write_text(code, encoding="utf-8")
        index = FakeIndex(packages)
        return check(load_project(tmp_path), index, between=between)  # type: ignore[arg-type]

    return runner


def symbols(result: Result) -> list[str]:
    return [str(f.symbol) for f in result.findings]


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """Show on GitHub what failed, as only people who signed in can read the logs there."""
    if report.failed and os.environ.get("GITHUB_ACTIONS") == "true":
        text = report.longreprtext[-1500:]
        for character, code in (("%", "%25"), ("\r", "%0D"), ("\n", "%0A")):
            text = text.replace(character, code)
        name = report.nodeid.split("[")[0].replace("::", " ")
        print(f"\n::error title={name}::{text}", flush=True)
