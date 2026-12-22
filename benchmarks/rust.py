"""Compare depfloor's answers about crates with what rustdoc says.

docs.rs publishes the output of rustdoc for the newest release of each crate. Ask depfloor
about every public item, variant and function of a type in it, and about invented names.

    uv run python benchmarks/rust.py [-v]

rustdoc only describes the features and the platform that docs.rs builds, so it can prove
that a name exists, but not that it does not. This downloads, but runs nothing.
"""

from __future__ import annotations

import gzip
import json
import os
import sys
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from depfloor.index import PackageIndexError, get
from depfloor.javascript.semver import SemVer
from depfloor.rust.crate import RustSymbol
from depfloor.rust.registry import CrateRegistry

WORK = Path(os.environ.get("DEPFLOOR_BENCHMARK_DIR", ".benchmark")).resolve() / "rust"

CRATES = """aes ahash aho-corasick anyhow arrayvec axum base64 bitflags bstr bumpalo bytemuck bytes
camino chrono clap color-eyre console crossterm csv dashmap digest encoding_rs eyre fastrand
flate2 futures getrandom glob half hashbrown heck hex hmac html5ever http httparse hyper
hyper-util image indexmap indicatif itertools itoa jiff libc log lru memchr metrics miette mime
mio moka nalgebra ndarray nom num-bigint num-traits once_cell opentelemetry ordered-float
parking_lot percent-encoding pest petgraph postgres-types proc-macro2 prometheus prost
pulldown-cmark quick-xml r2d2 rand ratatui rayon redb regex reqwest ring roxmltree rusqlite
rustix rustls ryu scraper serde serde_json sha1 slab sled smallvec socket2 strum syn sysinfo tar
tempfile time tokio tokio-postgres tokio-stream tokio-util toml tonic tower tracing
tracing-subscriber unicode-segmentation ureq url uuid walkdir winnow zerocopy zip""".split()

MAX_DEPTH = 6
Item = dict[str, Any]


def documentation(name: str) -> Item:
    path = WORK / f"{name}.json"
    if not path.exists():
        data = get(f"https://docs.rs/crate/{name}/latest/json.gz", 100 * 2**20)[0]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data)
    content: Item = json.loads(path.read_bytes())
    return content


def names(index: dict[str, Item], root: int, path: tuple[str, ...]) -> Iterator[tuple[str, ...]]:
    """The paths of everything public below an item. Invented names contain "invented"."""
    item = index.get(str(root))
    if not item or len(path) > MAX_DEPTH:
        return
    inner = item["inner"]
    children = [index[str(i)] for i in inner.get("module", {}).get("items", []) if str(i) in index]
    if "module" in inner:
        yield (*path, "Invented")
    for child in children:
        public = child["visibility"] == "public" or "macro" in child["inner"]
        used = child["inner"].get("use")
        if not public or "impl" in child["inner"] or (used and used["is_glob"]):
            continue
        name = (*path, used["name"] if used else child["name"])
        yield name
        target = used["id"] if used else child["id"]
        if target is not None:
            yield from names(index, target, name)
    for kind in {"struct", "enum", "union"} & inner.keys():
        yield (*path, "invented")
        for number in inner[kind].get("variants", []):
            if str(number) in index:
                yield (*path, index[str(number)]["name"])
        for number in inner[kind]["impls"]:
            block = index.get(str(number), {}).get("inner", {}).get("impl")
            for member in block["items"] if block and not block["trait"] else ():
                found = index.get(str(member))
                if found and found["visibility"] == "public":
                    yield (*path, found["name"])


def compare(name: str) -> tuple[str, Counter[str], list[str]]:
    counts: Counter[str] = Counter()
    wrong = []
    try:
        content = documentation(name)
        registry = CrateRegistry()
        crate = registry.package(registry.releases(name)[SemVer.parse(content["crate_version"])])
    except (PackageIndexError, KeyError) as exc:
        return f"{name}: {exc}", counts, wrong
    index = content["index"]
    crate_name = index[str(content["root"])]["name"]
    for path in set(names(index, content["root"], (crate_name,))):
        symbol = RustSymbol(path)
        kind = "invented" if path[-1].lower() == "invented" else "real"
        state = crate.state(symbol).value
        counts[f"{kind}: {state}"] += 1
        if kind == "real" and state == "missing":
            wrong.append(str(symbol))
    return f"{name} {content['crate_version']}", counts, wrong


def main() -> int:
    total: Counter[str] = Counter()
    with ProcessPoolExecutor(6) as pool:
        for title, counts, wrong in pool.map(compare, CRATES):
            total += counts
            if "-v" in sys.argv or wrong or not counts:
                print(title, dict(counts), *wrong)
    print("\ntotal", dict(total))
    return 1 if total["real: missing"] else 0


if __name__ == "__main__":
    sys.exit(main())
