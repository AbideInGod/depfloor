"""Run a check again whenever the project changes, or new releases may be out."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path

MAX_FILES = 50_000
SKIPPED = {
    "node_modules", "venv", "env", "target", "dist", "build", "out", "__pycache__", "site-packages",
    "vendor", "bin", "obj",
}  # fmt: skip
WAIT = 1.0  # seconds between two looks
QUIET = 0.3  # until nothing changes any more, such as when a branch is switched


def stamp(root: Path, ignored: set[Path]) -> dict[str, tuple[int, int]]:
    """When each file of the project was changed, and how large it is."""
    found: dict[str, tuple[int, int]] = {}
    for folder, inner, names in os.walk(root):
        inner[:] = [n for n in inner if n[0] != "." and n.lower() not in SKIPPED]
        for name in names:
            path = os.path.join(folder, name)
            if name[0] == "." or Path(path) in ignored:
                continue
            try:
                status = os.stat(path)
            except OSError:
                continue
            found[path] = status.st_mtime_ns, status.st_size
        if len(found) > MAX_FILES:
            break
    return found


def changed(before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]) -> list[str]:
    return sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))


def loop(
    root: Path,
    run: Callable[[], int],
    say: Callable[[str], None],
    minutes: float,
    ignored: set[Path],
    rounds: int = 0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Returns what the last run did, after ``rounds`` of them or Ctrl+C."""
    code = 0
    count = 0
    try:
        while True:
            before = stamp(root, ignored)
            code = run()
            count += 1
            if count == rounds:
                return code
            say(f"\nwatching {root.name}; stop with Ctrl+C")
            until = clock() + minutes * 60
            while True:
                sleep(WAIT)
                after = stamp(root, ignored)
                if files := changed(before, after):
                    while True:
                        sleep(QUIET)
                        later = stamp(root, ignored)
                        if later == after:
                            break
                        after = later
                    more = f" and {len(files) - 1} more" if len(files) > 1 else ""
                    say(f"\n{Path(files[0]).name}{more} changed")
                    break
                if clock() >= until:
                    say("\nlooking for new releases")
                    break
    except KeyboardInterrupt:
        return code
