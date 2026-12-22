"""Point depfloor.rb at a release on PyPI: python update.py [VERSION]

Without a version, it takes the newest one. Run it after the release is on PyPI.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any

FORMULA = Path(__file__).with_name("depfloor.rb")
VERSION = re.compile(r"[0-9]+(\.[0-9]+){1,3}")
FILES = "https://files.pythonhosted.org/packages/"


def about(package: str, version: str | None = None) -> dict[str, Any]:
    if version and not VERSION.fullmatch(version):
        raise SystemExit(f"not a version: {version}")
    path = f"{package}/{version}" if version else package
    with urllib.request.urlopen(f"https://pypi.org/pypi/{path}/json", timeout=30) as response:
        found: dict[str, Any] = json.load(response)
    return found


def sdist(release: dict[str, Any]) -> tuple[str, str]:
    """The address and the SHA-256 of the source archive."""
    for file in release["urls"]:
        url, digest = file["url"], file["digests"]["sha256"]
        if file["packagetype"] != "sdist" or file["yanked"]:
            continue
        if re.fullmatch(re.escape(FILES) + r"[\w./-]+\.tar\.gz", url) and re.fullmatch(
            r"[0-9a-f]{64}", digest
        ):
            return url, digest
    raise SystemExit(f"{release['info']['name']} has no usable source archive")


def rewrite(formula: str, releases: dict[str, dict[str, Any]]) -> str:
    for name, release in releases.items():
        url, digest = sdist(release)
        pattern = rf'url "{re.escape(FILES)}[^"]*/{name}-[^"/]+"(\s+)sha256 "[0-9a-f]+"'
        # Neither has a backslash, which would mean something here.
        formula, count = re.subn(pattern, rf'url "{url}"\1sha256 "{digest}"', formula)
        if count != 1:
            raise SystemExit(f"{FORMULA.name} should name {name} once, not {count} times")
    return formula


def main() -> None:
    version = sys.argv[1].removeprefix("v") if len(sys.argv) > 1 else None
    releases = {"depfloor": about("depfloor", version), "packaging": about("packaging")}
    text = rewrite(FORMULA.read_text(encoding="utf-8"), releases)
    FORMULA.write_text(text, encoding="utf-8", newline="\n")
    for name, release in releases.items():
        print(f"{name} {release['info']['version']}")


if __name__ == "__main__":
    main()
