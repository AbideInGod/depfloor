"""Runs depfloor in a browser. A browser has no sockets and no threads, so both get a stand-in.

The worker loads this file. Nothing here changes what depfloor answers: it only changes how
releases are downloaded.
"""

import concurrent.futures
import contextlib
import io
import json
import shutil
import time
from email.message import Message
from pathlib import Path

from js import XMLHttpRequest, progress
from pyodide.ffi import JsException


class OneByOne:
    """Stands in for ThreadPoolExecutor."""

    def __init__(self, max_workers=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def map(self, function, *items):
        return iter([function(*arguments) for arguments in zip(*items, strict=False)])


concurrent.futures.ThreadPoolExecutor = OneByOne

import depfloor.index as index  # noqa: E402

ATTEMPTS = 3
MAX_CACHE = 300 * 1024 * 1024
CACHE = Path("/cache")
PROJECT = Path("/project")


def get(url, limit, headers=None):
    """As depfloor.index.get, but the browser follows redirects and unpacks gzip."""
    index.check_url(url)
    progress(f"Reading {url.rstrip('/').rpartition('/')[2]}")
    for attempt in range(ATTEMPTS):
        request = XMLHttpRequest.new()
        request.open("GET", url, False)
        request.responseType = "arraybuffer"
        request.timeout = 120_000
        for name, value in (headers or {}).items():
            if name != "Accept-Encoding":  # The browser sets this one itself.
                request.setRequestHeader(name, value)
        try:
            request.send()
            status = request.status
        except JsException:
            status = 0
        if 0 < status < 500:
            break
        if attempt < ATTEMPTS - 1:
            time.sleep(2**attempt)
    if not status:
        raise index.PackageIndexError(f"cannot fetch {url}: the browser got no answer")
    if status >= 400:
        raise index.PackageIndexError(f"HTTP {status} for {url}")
    index.check_url(request.responseURL, url)
    if request.response.byteLength > limit:
        raise index.PackageIndexError(f"{url} is larger than {limit // 2**20} MB")
    received = Message()
    if "Range" in (headers or {}) and (part := request.getResponseHeader("Content-Range")):
        received["Content-Range"] = part
    return request.response.to_bytes(), received, request.responseURL


# The other modules import this function by name, so this has to come before them.
index.get = get
index.cache_dir = lambda: CACHE

from depfloor import cli, report  # noqa: E402

_as_json = report.as_json


def _with_text(result, base):
    return json.dumps(
        {"text": report.text(result, base), "data": json.loads(_as_json(result, base))}
    )


report.as_json = _with_text


def _manifest(language, text):
    """Lines such as `anyio>=3` are enough for Python."""
    lines = [line.strip().strip(",") for line in text.splitlines()]
    lines = [line for line in lines if line and not line.startswith("#")]
    if language != "python" or any(line.startswith("[") for line in lines):
        return text
    listed = ", ".join(json.dumps(line.strip("\"'")) for line in lines)
    return f'[project]\nname = "playground"\nversion = "1"\ndependencies = [{listed}]\n'


def run(language, code_name, code, manifest_name, manifest):
    shutil.rmtree(PROJECT, ignore_errors=True)
    (PROJECT / code_name).parent.mkdir(parents=True)
    (PROJECT / code_name).write_text(code, "utf-8")
    (PROJECT / manifest_name).write_text(_manifest(language, manifest), "utf-8")
    if (
        CACHE.exists()
        and sum(f.stat().st_size for f in CACHE.rglob("*") if f.is_file()) > MAX_CACHE
    ):
        shutil.rmtree(CACHE, ignore_errors=True)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--format", "json", "--language", language, str(PROJECT)])
    found = json.loads(out.getvalue()) if out.getvalue() else {"text": "", "data": None}
    return json.dumps({"code": code, "error": err.getvalue(), **found})
