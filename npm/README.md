# depfloor

Finds the APIs that you use but your declared dependency versions lack. For example, a library that uses hooks but declares `"react": "^16.0.0"` gets this:

```text
react.useState does not exist in react 16.0.0, which `^16.0.0` allows; added in 16.8.0 or earlier
    src/state.ts:2:16
```

**This package is only a wrapper.** depfloor is a Python program. The wrapper starts it with [uv](https://docs.astral.sh/uv/), or with [pipx](https://pipx.pypa.io/) if there is no uv, so one of the two must be installed. If neither is there, it tells you how to install uv and stops. It does not install uv for you, has no dependencies, and runs nothing when it is installed.

```console
$ npx depfloor
$ npx depfloor --fix
```

or, for a script in `package.json`:

```console
$ npm install --save-dev depfloor
```

The first run takes longer: uv then downloads depfloor from [PyPI](https://pypi.org/project/depfloor/), and Python 3.12 or newer if you do not have it. With pipx, you need that Python yourself. Version 0.7.1 of this package runs version 0.7.1 of depfloor, and so on.

The wrapper ignores uv's configuration files, so that a project cannot choose where the program comes from. If you need another package index, set the environment variable `UV_DEFAULT_INDEX`.

All arguments are passed on. The exit code is 0 if there are no problems, 1 if there are, and 2 if the check could not be completed, also when uv is missing.

If you have uv, `uvx depfloor` does the same without npm. The [documentation](https://github.com/AbideInGod/depfloor#readme) has the options and the other languages: Python, PHP, Rust, Go, Java and C#.
