# Contributing

Bug reports are as valuable as code. The most useful one is a **false positive**:
depfloor reported a symbol that does exist in that release.

## Setup

```console
$ uv sync
$ uv run pytest
$ uv run ruff check && uv run ruff format && uv run mypy
```

## How it works

| Module | Job |
| --- | --- |
| `metadata.py` | Finds the declared dependencies, wherever they are |
| `setup_py.py` | Reads a `setup.py` without running it |
| `project.py` | Combines the requirements and finds source files |
| `usage.py` | Lists the third-party symbols and keyword arguments the source uses |
| `index.py` | Lists and downloads releases |
| `api.py` | Answers "does this symbol exist in this release?" from the archive |
| `check.py` | Compares both ends of each range and searches for the boundary |
| `report.py` | Formats the result |

## The one rule

`Package.state()` may answer `UNKNOWN` whenever it likes, but it must never answer
`MISSING` for something that exists. If a change makes depfloor find more, run the
accuracy benchmark, which installs real releases and compares:

```console
$ uv run python benchmarks/accuracy.py
```

It must report no false findings.

## Good places to start

Each of these is a real gap, listed by the benchmark as `missed`:

- Classes built by `@dataclass` or `attrs`: work out their `__init__` keywords.
- Modules with a `__getattr__` that only handles deprecated names, such as `pytest`.
- Keyword arguments of symbols that are re-exported from a submodule of the same name.
- Poetry constraints with alternatives (`^1 || ^2`).
- Methods called on instances (`client = Client(); client.new_method()`).

Please open an issue before a large change, and add a test for every behaviour you change.
AI-assisted contributions are fine if you have understood and tested them yourself.
