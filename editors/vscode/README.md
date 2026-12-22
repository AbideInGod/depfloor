# depfloor for VS Code

Does your code work with the oldest dependency versions you allow? And with the newest? [depfloor](https://github.com/AbideInGod/depfloor) compares the names you use with the releases that your declared version ranges allow. This extension shows what it finds as warnings in your files:

```text
anyio.Path does not exist in anyio 3.0.0, which `>=3` allows; added in 3.3.0
```

It checks Python, JavaScript, TypeScript, PHP, Rust, Go, Java, Kotlin, C#, Ruby, Dart, Swift, C, C++, Scala, Clojure, Elixir, Erlang, R, Julia and Lua projects, and Bash scripts if you set `depfloor.language` to `shell`.

## You need uv

depfloor is a Python program, which the extension runs with `uvx`. [Install uv](https://docs.astral.sh/uv/getting-started/installation/) first. The extension does not install it for you; if it is missing, it says so and links to the instructions. On the first check, uv downloads depfloor from PyPI, and Python if you have none that is new enough.

## What it does

- It checks a folder when you open it, and again when you save a source or manifest file such as `package.json`. The item in the status bar shows the result; click it to check again, or to stop.
- **depfloor: Check project** checks now.
- **depfloor: Raise lower bounds** lists the bounds that are too low, asks you, and then changes them in the files that declare them. This is for Python, JavaScript, TypeScript, PHP and Rust.
- The light bulb next to a problem offers to raise the bound, to copy code that works with both versions, or to ignore the line.
- Names that a package calls deprecated are struck out. Packages that you import but do not list are noted.
- **depfloor: Show output** tells what was skipped or could not be checked. A check that was not completed has a question mark, not a check mark.

The first check of a project can take a minute, as it downloads the releases to compare. Later ones use the cache.

## Settings

| Setting | Effect |
| --- | --- |
| `depfloor.run` | `automatic`, or `manual` to check only with the command |
| `depfloor.projects` | What to check if it is not the folder itself, such as `["api", "web"]` |
| `depfloor.language` | What to check if a directory has several kinds of projects |
| `depfloor.between` | Also check releases between the oldest and the newest |
| `depfloor.uvxPath` | The full path of `uvx`, if it is not found |
| `depfloor.path` | The full path of an installed depfloor, to use instead of `uvx` |

The last two can only be set for your computer, not by a project.

## Privacy and safety

depfloor reads your files on your computer and never installs, imports or runs your project or its dependencies. It asks package registries, such as PyPI or npm, for the names of your dependencies. The extension collects nothing. It is off in folders that you do not trust.
