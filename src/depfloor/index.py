"""Download releases from a package index. Nothing downloaded is ever executed."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from dataclasses import dataclass
from email.message import Message as HTTPMessage
from functools import cache
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import (
    InvalidSdistFilename,
    InvalidWheelFilename,
    parse_sdist_filename,
    parse_wheel_filename,
)
from packaging.version import Version

from . import __version__

MAX_ARCHIVE = 150 * 1024 * 1024
MAX_INDEX = 40 * 1024 * 1024
DEFAULT_INDEX = "https://pypi.org/simple/"
INDEX_HEADERS = {"Accept": "application/vnd.pypi.simple.v1+json", "Accept-Encoding": "gzip"}
TAIL = 1024 * 1024
ATTEMPTS = 3
MAX_SECONDS = 600  # for one download


class PackageIndexError(Exception):
    """An index or download problem; the message is meant for the user."""

    def __init__(self, message: str) -> None:
        # The address of an index can have a password in it: https://user:password@host/
        super().__init__(re.sub(r"//[^/\s@]*@", "//", message))


class TooLargeError(PackageIndexError):
    """The release is too large to check, which is not a failure."""


@dataclass(frozen=True)
class Archive:
    filename: str
    url: str
    sha256: str
    size: int
    is_wheel: bool
    pure: bool
    uploaded: str = ""  # when, if the index says so


def cache_dir() -> Path:
    if override := os.environ.get("DEPFLOOR_CACHE_DIR"):
        return Path(override)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = str(Path.home() / "Library" / "Caches")
    else:
        base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "depfloor"


def check_url(url: str, previous: str | None = None) -> None:
    try:
        scheme = urlsplit(url).scheme
        secure = previous is not None and urlsplit(previous).scheme == "https"
    except ValueError as exc:
        raise PackageIndexError(f"invalid URL {url!r}") from exc
    if scheme not in ("https", "http"):
        raise PackageIndexError(f"refusing to open non-HTTP URL {url}")
    if secure and scheme != "https":
        raise PackageIndexError(f"refusing to go from https to {url}")


class _SafeRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> urllib.request.Request | None:
        check_url(newurl, req.full_url)
        found = super().redirect_request(req, fp, code, msg, headers, newurl)
        # What signs in to one server is not for another.
        if found and urlsplit(newurl).netloc != urlsplit(req.full_url).netloc:
            found.remove_header("Authorization")
        return found


def _receive(response: Any, limit: int, deadline: float) -> bytes:
    """The timeout of a connection starts anew with each byte, so there is a deadline, too."""
    parts = []
    left = limit + 1
    while left > 0 and (part := response.read1(min(left, 1024 * 1024))):
        parts.append(part)
        left -= len(part)
        if time.monotonic() > deadline:
            raise ValueError("it takes too long")
    received = b"".join(parts)
    expected = response.length  # what is still missing, if the server said how much there is
    if left > 0 and expected:
        raise OSError(f"the connection ended {expected} bytes early")
    return received


def get(
    url: str, limit: int, headers: dict[str, str] | None = None, data: bytes | None = None
) -> tuple[bytes, HTTPMessage, str]:
    """With ``data``, send that, too."""
    check_url(url)
    opener = urllib.request.build_opener(_SafeRedirects)
    agent = {"User-Agent": f"depfloor/{__version__}"}
    request = urllib.request.Request(url, data, agent | (headers or {}))
    deadline = time.monotonic() + MAX_SECONDS
    try:
        for attempt in range(ATTEMPTS):
            try:
                with opener.open(request, timeout=30) as response:
                    body = _receive(response, limit, deadline)
                    received: HTTPMessage = response.headers
                    final_url: str = response.url
                break
            except (OSError, HTTPException) as exc:
                permanent = isinstance(exc, urllib.error.HTTPError) and exc.code < 500
                if permanent or attempt == ATTEMPTS - 1:
                    raise
                time.sleep(2**attempt)
        if received.get("Content-Encoding") == "gzip":
            body = zlib.decompressobj(31).decompress(body, limit + 1)
    except urllib.error.HTTPError as exc:
        raise PackageIndexError(f"HTTP {exc.code} for {url}") from exc
    except (OSError, HTTPException, ValueError, zlib.error) as exc:
        raise PackageIndexError(f"cannot fetch {url}: {exc}") from exc
    if len(body) > limit:
        raise PackageIndexError(f"{url} is larger than {limit // 2**20} MB")
    return body, received, final_url


def store(path: Path, data: bytes) -> None:
    temp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temp = handle.name
            handle.write(data)
        os.replace(temp, path)
    except OSError:  # The cache is only an optimisation.
        if temp:
            Path(temp).unlink(missing_ok=True)


class _Tail(io.BytesIO):
    """The end of a remote file, addressed with the offsets of the whole file."""

    def __init__(self, data: bytes, total: int) -> None:
        super().__init__(data)
        self.missing = total - len(data)

    def seek(self, offset: int, whence: int = 0) -> int:
        if whence == 0:
            offset -= self.missing
            if offset < 0:
                raise OSError("outside the downloaded part")
        return super().seek(offset, whence) + self.missing

    def tell(self) -> int:
        return super().tell() + self.missing


class Index:
    def __init__(self, url: str = DEFAULT_INDEX, cache: Path | None = None) -> None:
        self.url = url.rstrip("/") + "/"
        self.cache = cache or cache_dir()

    include_yanked = False  # to compare them, as nobody should install them

    def releases(self, name: str, pythons: list[str]) -> dict[Version, Archive]:
        """Every release that is not yanked and can be installed on one of ``pythons``."""
        body, _, base = get(f"{self.url}{name}/", MAX_INDEX, INDEX_HEADERS)
        try:
            files = json.loads(body)["files"]
        except (ValueError, KeyError, TypeError, RecursionError) as exc:
            raise PackageIndexError(f"{self.url} does not support the JSON simple API") from exc
        if not isinstance(files, list):
            raise PackageIndexError(f"{self.url} sent an invalid file list for {name}")
        found: dict[Version, list[tuple[tuple[int, bool, int], Archive]]] = {}
        for item in files:
            try:
                parsed = _parse_file(item, base, pythons, self.include_yanked)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue  # Not a file that an installer could use either.
            if parsed:
                version, rank, archive = parsed
                found.setdefault(version, []).append((rank, archive))
        return {
            version: min(found[version], key=lambda f: f[0])[1]
            for version in sorted(found)
            if any(rank[0] != UNSUITABLE for rank, _ in found[version])
        }

    def fetch(self, archive: Archive) -> bytes:
        path = self._path(archive)
        try:
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() == archive.sha256:
                return data
        except OSError:
            pass
        if archive.size > MAX_ARCHIVE:
            raise TooLargeError(f"{archive.filename} is larger than {MAX_ARCHIVE // 2**20} MB")
        data = get(archive.url, MAX_ARCHIVE)[0]
        if hashlib.sha256(data).hexdigest() != archive.sha256:
            raise PackageIndexError(f"sha256 mismatch for {archive.filename}")
        store(path, data)
        return data

    def listing(self, archive: Archive) -> list[str] | None:
        """File names in a wheel, read from its last bytes, or None if unavailable.

        This cannot be verified against the hash of the whole file. So it is never
        cached, and only used to decide whether the archive is worth downloading.
        """
        if not archive.is_wheel or archive.size <= TAIL or self._path(archive).exists():
            return None
        try:
            body, headers, _ = get(archive.url, TAIL, {"Range": f"bytes=-{TAIL}"})
            total = int((headers.get("Content-Range") or "").rpartition("/")[2])
            return zipfile.ZipFile(_Tail(body, total)).namelist()
        except (PackageIndexError, ValueError, OSError, zipfile.BadZipFile):
            return None

    def _path(self, archive: Archive) -> Path:
        # The digest is validated as hex, so it is safe to use as a file name.
        return self.cache / "archives" / archive.sha256


# Ranks of files of one release; the best one is read.
INSTALLABLE_WHEEL, OTHER_WHEEL, SDIST = range(3)
UNSUITABLE = OTHER_WHEEL  # Good to read if there is an sdist, but not installable.


@cache
def _supports(interpreter: str, abi: str, python: str) -> bool:
    """Whether CPython ``python`` could install a wheel with these tags."""
    minor = int(python.split(".")[1])
    match = re.fullmatch(r"(py|cp)3(\d*)", interpreter)
    if not match:
        return False
    kind, tagged = match[1], int(match[2] or 0)
    if kind == "py" or abi in ("abi3", "none"):
        return tagged <= minor
    return tagged == minor


@cache
def _matching(requires: str, pythons: tuple[str, ...]) -> list[str]:
    try:
        spec = SpecifierSet(requires)
    except InvalidSpecifier:
        return list(pythons)
    return [p for p in pythons if spec.contains(p)]


def _parse_file(
    item: Any, base: str, pythons: list[str], include_yanked: bool = False
) -> tuple[Version, tuple[int, bool, int], Archive] | None:
    filename = item["filename"]
    digest = item["hashes"]["sha256"].lower()
    if (item.get("yanked") and not include_yanked) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        return None
    if requires := item.get("requires-python"):
        pythons = _matching(requires, tuple(pythons))
        if not pythons:
            return None
    pure = True
    kind = SDIST
    try:
        if filename.endswith(".whl"):
            _, version, _, tags = parse_wheel_filename(filename)
            pure = any(tag.platform == "any" for tag in tags)
            installable = any(_supports(t.interpreter, t.abi, p) for t in tags for p in pythons)
            kind = INSTALLABLE_WHEEL if installable else OTHER_WHEEL
            if all(tag.interpreter.startswith("py2") for tag in tags):
                return None
        else:
            _, version = parse_sdist_filename(filename)
    except (InvalidWheelFilename, InvalidSdistFilename):
        return None
    size = int(item.get("size") or 0)
    url = urljoin(base, item["url"])
    check_url(url, base)
    uploaded = item.get("upload-time")
    uploaded = uploaded if isinstance(uploaded, str) else ""
    archive = Archive(filename, url, digest, size, kind != SDIST, pure, uploaded)
    return version, (kind, not pure, size), archive
