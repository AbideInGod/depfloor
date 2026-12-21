# depfloor

**Does your code really work with the oldest dependency versions you claim to support?**

`dependencies = ["somelib>=1.0"]` is a promise. It quietly breaks the day someone uses a
parameter that somelib added in 1.4. Your tests pass, because they run against the newest
release, and a user with an older one gets a `TypeError`.

depfloor finds these broken promises in seconds. It downloads the oldest and the newest
release that each dependency range allows, reads their source, and compares it with what
your code uses. **It never installs, imports or runs anything**, neither your
dependencies nor your code.

A real result, from litestar 2.25.0 (2 of 31 findings shown):

```console
$ depfloor
advanced_alchemy.repository.ModelT does not exist in advanced-alchemy 0.2.2, which `>=0.2.2` allows; added in 0.16.0
    litestar/contrib/sqlalchemy/repository/__init__.py:22:17

anyio.Path does not exist in anyio 3.0.0, which `>=3` allows; added in 3.3.0
    litestar/file_system.py:6:30
    litestar/stores/file.py:9:19

Raise these lower bounds, or guard the newer API:
    advanced-alchemy>=0.18.0
    anyio>=3.3.0
    msgspec>=0.18.6
```

## Use

Run it in a directory with a `pyproject.toml`. It needs Python 3.12 or newer to run, but
your project can support any version.

```console
$ uvx depfloor
```

Or as a [pre-commit](https://pre-commit.com) hook:

```yaml
- repo: https://github.com/AbideInGod/depfloor
  rev: v0.1.0
  hooks:
    - id: depfloor
```

It reports:

- **Too new:** a module, name, class member or keyword argument that is missing at the
  oldest allowed release, and which release added it.
- **Removed:** the same, missing at the newest allowed release, and which release removed it.

| Option | Meaning |
| --- | --- |
| `--format json` or `--format github` | Output for scripts, or annotations on pull requests |
| `--no-locate` | Skip the search for the release that made the change (fewer downloads) |
| `--index-url URL` | Another index; it must support the [JSON simple API](https://peps.python.org/pep-0691/) |
| `-v` | List every dependency checked and every use of each symbol |

The exit code is 0 if there are no problems, 1 if there are, and 2 if the check could not
be done, so a run that checked nothing never looks like a pass.

## When it is wrong, or you know better

Uses inside `try`/`except ImportError`, `hasattr()`, version checks and `TYPE_CHECKING`
are understood and not reported. For the rest:

```python
from lib import new_thing  # depfloor: ignore
```

```toml
[tool.depfloor]
ignore = ["lib", "otherlib.new_thing"]  # a whole package, or one symbol as printed
source = ["src"]                        # default: src/, or the package named like the project
exclude = ["src/app/_vendor/*"]
```

## How far to trust it

depfloor only reports a symbol if it is provably there at one end of the range **and**
provably missing at the other. Anything dynamic, compiled or unclear is left out.

To measure that, the [benchmark](https://github.com/AbideInGod/depfloor/blob/main/benchmarks/accuracy.py) takes every symbol that 29 popular
projects use from 23 packages, installs an old and the newest release of each package, and
asks Python itself:

| | |
| --- | --- |
| Reported, and confirmed by Python | 243 |
| Reported, but wrong | 0 |
| Real, but missed | 43 |
| Could not be tested (the old release does not import on current Python, for example) | 553 |

So a clean run is good evidence, not proof. It does not see:

- methods called on instances, as in `client = Client(); client.new_method()`
- behaviour that changed while the name stayed the same
- compiled modules, and names created at runtime
- dependencies without a lower bound, which it lists as skipped
- dependencies outside `[project]`, such as Poetry's own table or `dynamic` ones

And it cannot know that a function is only ever called with a newer version installed. If
the check for that is in the caller, you will need an `ignore`.

## Compared with other tools

- **Running your tests with `uv run --resolution lowest-direct`** catches changes in
  behaviour too, but only in code your tests reach, and only if the old versions still
  install. Do both if you can; depfloor is the quick one that needs no setup.
- **A type checker with the old versions installed** also finds missing names, for
  packages that had type hints back then.
- **[vermin](https://pypi.org/project/vermin/)** answers the same question for Python
  itself.

## Contributing

False positive reports are especially welcome. [CONTRIBUTING.md](https://github.com/AbideInGod/depfloor/blob/main/CONTRIBUTING.md) explains
how it works and lists good places to start. MIT licensed.
