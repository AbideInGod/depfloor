"""Model what an npm package exports by reading its files, never running them.

``MISSING`` is only given if the package is made of ES modules that were read
completely, if nothing can add to what its CommonJS modules export, or if the name does
not occur anywhere in it, not even in a comment.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from itertools import count
from typing import Any

from ..api import State
from .commonjs import read_commonjs
from .declarations import Declarations, entry_of
from .holders import changes, changes_unnamed, uses_this
from .options import Functions
from .tokens import TokenCache, Tokens, closing, names_in_braces, tokenize

SCRIPTS = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".mts", ".cts")
TYPES = (".d.ts", ".d.mts", ".d.cts")
EXTENSIONS = ("", ".js", ".mjs", ".cjs", ".json", ".node")
MAX_ENTRIES = 50
# Members of functions, classes, event emitters and streams, which many packages export.
INHERITED = {
    "apply", "bind", "call", "toString", "constructor", "hasOwnProperty", "isPrototypeOf",
    "propertyIsEnumerable", "toLocaleString", "valueOf", "length", "name", "prototype",
    "arguments", "caller", "on", "once", "off", "emit", "listeners", "rawListeners",
    "addListener", "removeListener", "removeAllListeners", "prependListener",
    "prependOnceListener", "eventNames", "listenerCount", "setMaxListeners", "getMaxListeners",
    "defaultMaxListeners", "EventEmitter", "EventEmitterAsyncResource", "addAbortListener",
    "captureRejectionSymbol", "captureRejections", "errorMonitor", "getEventListeners",
    "usingDomains", "init", "pipe", "read", "write", "end", "destroy", "from", "Readable",
    "message", "stack", "cause", "captureStackTrace", "stackTraceLimit", "super_",
    "Writable", "Duplex", "Transform", "PassThrough", "Stream",
}  # fmt: skip
MAX_FOLLOWED = 5_000
MAX_FOREIGN = 50
MAX_TOKENIZED = 16 * 1024 * 1024  # of source, to see who changes a module
MAX_TOKENIZED_AGAIN = 64 * 1024 * 1024  # because other files were used in the meantime
MAX_READ = 32 * 1024 * 1024  # of source, to find what it exports
MAX_LOADS = 200_000  # places in a package that load a file
MAX_TARGET = 1_000  # characters of a path in "exports"
TOKENS = TokenCache(4_000_000)
NUMBERS = count()
MAX_DEPTH = 3  # packages that pass on names of other packages

# Ways to pass on everything that another package exports.
FOREIGN_NAMES = re.compile(
    rb"""(?: export\s*\*\s*from\s*
    | (?:__exportStar|__export|__reExport)\([^()]{0,200}require\(\s*
    | exports\s*=\s*(?:[\w$.]+\(\s*){0,5}require\(\s*
    | (?<!\.)\.\.\.(?!\.)\s*(?:[\w$.]+\(\s*){0,5}require\(\s*
    )["']([^."'][^"'\n]*)""",
    re.VERBOSE,
)
# Ways to export names that code composes.
COMPOSED_NAMES = re.compile(
    rb"""require\(\s*["'][^"'\n]*(?<!package)\.json["'] | exports\[\s*[^"'\]\s]
    | defineProperty\(\s*(?:module\.)?exports\s*,\s*[A-Za-z_$]
    | assign\(\s*(?:module\.)?exports\b
    | exports\s*=\s*new\s+Proxy""",
    re.VERBOSE,
)
# Ways to get a module without its name, or all of them.
UNNAMED = re.compile(
    rb"""\brequire\(\s*[^"'\s)] | \bimport\(\s*[^"'\s)] | require\.(?:cache|context|main)
    | module\.(?:parent|children|constructor) | createRequire | _load\b""",
    re.VERBOSE,
)
# exports.name = require("./file"), but classes are called with `new`
PASSED_ON = re.compile(
    rb"""(?:\bexports\.|\b\w+\.|[{,]\s*)[a-z_$][\w$]*\s*[=:]\s*require\(\s*["'](\.{1,2}/[^"'\n]*)["']"""
)
PATHS = re.compile(rb"""["'](\.{1,2}(?:/[^"'\n]*)?)["']""")
IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*")
NOT_FOR_OTHERS = re.compile(
    r"(?i)^(?:index|main|gulpfile|gruntfile|jakefile|makefile|build|test|tests|example|bench\w*|"
    r"setup|rollup\b.*|webpack\b.*|karma\b.*|jest\b.*|babel\b.*|bower|component)$|\.|\bconfig\b"
)
# In bundles, "exports" may belong to a module inside.
BUNDLED = re.compile(rb"__webpack_require__|__commonJS|parcelRequire|_dereq_")


@dataclass(frozen=True)
class JsSymbol:
    """``name`` imported from the module ``specifier``, or the module itself."""

    specifier: str
    name: str | None = None
    of_default: bool = False  # a member of what `import x from "..."` gives
    keyword: str | None = None  # an option in the object that is given to the function
    position: int = 0  # of that object in the arguments
    member: str | None = None  # of an object that `new name()` makes

    @property
    def path(self) -> tuple[str, ...]:
        return tuple(p for p in (self.specifier, self.name, self.member) if p)

    def __str__(self) -> str:
        path = ".".join(self.path)
        if self.member:
            made = self.specifier if self.name == "default" else f"{self.specifier}.{self.name}"
            return f"{made}().{self.member}"
        return f"{path}({{ {self.keyword} }})" if self.keyword else path


def package_name(specifier: str) -> str:
    return "/".join(specifier.split("/")[: 2 if specifier.startswith("@") else 1])


# Finds the newest release of a package that a range allows, if it can.
Resolver = Callable[[str, str], "JsPackage | None"]


@dataclass
class _File:
    names: set[str] = field(default_factory=set)
    stars: list[str] = field(default_factory=list)
    foreign: set[str] = field(default_factory=set)  # packages in `stars`
    unsure: set[str] = field(default_factory=set)
    annotated: bool = False
    complete: bool = True
    is_module: bool = False
    skipped: bool = False  # as reading it would take too long


class JsPackage:
    def __init__(
        self, files: dict[str, bytes | None], resolver: Resolver = lambda name, declared: None
    ) -> None:
        """``files`` has the content of scripts and of package.json files."""
        self.files = files
        self.resolver = resolver
        self.manifest = self._manifest("package.json")
        self._read: dict[str, _File] = {}
        self._scripts = [d for p, d in files.items() if d is not None and p.endswith(SCRIPTS)]
        unread = any(
            d is None and p.endswith((*SCRIPTS, ".node", ".wasm")) for p, d in files.items()
        )
        runtime = [
            d for p, d in files.items() if d and p.endswith(SCRIPTS) and not p.endswith(TYPES)
        ]
        self._open = unread or any(COMPOSED_NAMES.search(data) for data in self._scripts)
        self._foreign = {
            package_name(m[1].decode("utf-8", "replace"))
            for data in runtime
            for m in FOREIGN_NAMES.finditer(data)
        } - {str(self.manifest.get("name"))}
        self._foreign_states: dict[tuple[str, str, int], State] = {}
        self._mentions: dict[tuple[str, int], bool] = {}
        self.size = sum(len(data) for data in files.values() if data)  # roughly, in memory
        self._number = next(NUMBERS)
        self._reliable: dict[str, bool] = {}  # for each file that was split into tokens
        self._tokenized = self._tokenized_again = self._read_bytes = 0
        self._exported: dict[str, _File] = {}
        self._mains: dict[str, str | None] = {}
        self._loads: dict[str, dict[str, list[int]]] = {}
        self._using_this: dict[str, bool] = {}
        self._users: dict[str, set[str]] | None = None
        self._changed: dict[str, bool] = {}
        self._set_on_objects: dict[str, bool] = {}
        self._declarations = Declarations(files)

    def _manifest(self, path: str) -> dict[str, Any]:
        try:
            content = json.loads(self.files.get(path) or b"{}")
        except (ValueError, RecursionError):
            return {}
        return content if isinstance(content, dict) else {}

    # -- questions ---------------------------------------------------------

    def state(self, symbol: JsSymbol) -> State:
        try:
            if symbol.member:
                return self._made(symbol, symbol.member)
            if symbol.keyword:
                return self._option(symbol, symbol.keyword)
            return self._state(symbol)
        except RecursionError:
            return State.UNKNOWN

    def _declared_in(self, symbol: JsSymbol) -> str | None:
        """The file with the TypeScript declarations for what an import gives."""
        subpath = symbol.specifier[len(package_name(symbol.specifier)) + 1 :]
        exports = self.manifest.get("exports")
        return entry_of(
            self.manifest,
            lambda: _select(exports, subpath) if exports is not None else None,
            self.files,
            subpath,
            self._entries(subpath)[1],
        )

    def _made(self, symbol: JsSymbol, member: str) -> State:
        """Whether objects of a class have a member.

        Declarations can lack what the code has. So it is only missing if they lack it, and
        no file of the package has the name anywhere.
        """
        state = self._state(replace(symbol, member=None))
        if state is not State.EXISTS:
            return state
        entry = self._declared_in(symbol)
        found = self._declarations.members(entry, symbol.name or "") if entry else None
        if found is None or member in found.hidden:
            return State.UNKNOWN
        if member in found.names:
            return State.EXISTS
        is_gone = found.complete and member not in INHERITED and self._never_mentions(member)
        return State.MISSING if is_gone else State.UNKNOWN

    def deprecated(self, symbol: JsSymbol) -> str | None:
        """What the declarations say, or None if it is not surely deprecated."""
        if symbol.keyword or symbol.name is None or symbol.of_default:
            return None
        entry = self._declared_in(symbol)
        if entry is None:
            return None
        if not symbol.member:
            return self._declarations.deprecated(entry, symbol.name)
        found = self._declarations.members(entry, symbol.name)
        notes = found.notes.get(symbol.member, []) if found else []
        return notes[-1] if notes and None not in notes else None

    def declares(self, name: str) -> State:
        """Whether the declarations for TypeScript have the name anywhere, such as for a type.

        If they take everything from another package, it may be there.
        """
        word = re.escape(name.encode())
        pattern = re.compile(rb"(?<![\w$])" + word + rb"(?![\w$])")
        others = re.compile(rb"export\s*\*\s*from\s*['\"][^.'\"]")
        files = [d for p, d in self.files.items() if p.endswith(TYPES)]
        if any(d and pattern.search(d) for d in files):
            return State.EXISTS
        is_open = any(d is None or others.search(d) for d in files)
        return State.UNKNOWN if is_open else State.MISSING

    @property
    def is_open(self) -> bool:
        """Whether what the package itself exports was not read completely."""
        state, entries = self._entries("")
        found = [self._exports(entry) for entry in entries]
        return state is State.EXISTS and any(not f.complete or bool(f.foreign) for f in found)

    def public(self, package: str) -> list[JsSymbol]:
        """The names that others can import, as far as they are known."""
        exports = self.manifest.get("exports")
        paths = [""]
        if isinstance(exports, dict) and any(str(k).startswith(".") for k in exports):
            keys = [k for k in exports if k.startswith(".") and "*" not in k and k[-1] != "/"]
            paths = ["" if k == "." else k[2:] for k in keys if not k.endswith(".json")]
        else:
            # Those next to package.json are often meant for others, such as "uuid/v4".
            main = {e for _, entries in [self._entries("")] for e in entries}
            tops = [
                p.rpartition(".")[0]
                for p in sorted(self.files)
                if p.endswith((".js", ".mjs", ".cjs")) and "/" not in p and p not in main
            ]
            paths += [p for p in tops if p[:1] != "." and not NOT_FOR_OTHERS.search(p)]
        found = []
        for path in dict.fromkeys(paths[:MAX_ENTRIES]):
            state, entries = self._entries(path)
            if state is not State.EXISTS:
                continue
            specifier = f"{package}/{path}" if path else package
            found.append(JsSymbol(specifier))
            names = {name for entry in entries for name in self._exports(entry).names}
            found += [JsSymbol(specifier, n) for n in sorted(names) if n and n[0] != "_"]
        return found

    def is_function(self) -> bool | None:
        """Whether the package itself can be called, or None if that is unclear."""
        answers = {self._gives_function(entry) for entry in self._entries("")[1]}
        return answers.pop() if len(answers) == 1 else None

    def _gives_function(self, path: str) -> bool | None:
        if self._file(path).is_module:
            return False
        tokens = self._tokenize(path) if path.endswith(SCRIPTS) else None
        if tokens is None:
            return None
        texts = [t.text for t in tokens]
        starts = [
            i + 4
            for i in tokens.names.get("module", ())
            if texts[i + 1 : i + 4] == [".", "exports", "="]
        ]
        if not starts:
            return False if tokens.names.get("exports") else None
        if len(starts) > 1 or starts[0] + 1 >= len(texts):
            return None
        word, after = texts[starts[0]], texts[starts[0] + 1]
        if word == "exports" and after == "=":
            word, after = texts[starts[0] + 2], ""
        if word in ("function", "class") or (word == "async" and after == "function"):
            return True
        if word == "{":
            return False
        if after in (".", "(", "[", "?") or not IDENTIFIER.fullmatch(word):
            return None
        kinds = {texts[i - 1] for i in tokens.names[word] if i}
        return True if kinds & {"function", "class"} else None

    def _option(self, symbol: JsSymbol, option: str) -> State:
        state = self._state(replace(symbol, keyword=None, position=0))
        if state is not State.EXISTS or symbol.name is None or symbol.of_default:
            return state if state is State.MISSING else State.UNKNOWN
        entries = self._entries(symbol.specifier[len(package_name(symbol.specifier)) + 1 :])[1]
        functions = Functions(
            self._tokenize,
            lambda path, target: self._resolve(_join(path, target)),
            lambda path: self._file(path).stars,
        )
        found = {functions.state(e, symbol.name, symbol.position, option) for e in entries}
        return found.pop() if len(found) == 1 else State.UNKNOWN

    def _state(self, symbol: JsSymbol, depth: int = 0) -> State:
        subpath = symbol.specifier[len(package_name(symbol.specifier)) + 1 :]
        state, entries = self._entries(subpath)
        if state is not State.EXISTS or symbol.name is None:
            return state
        found = [self._exports(entry) for entry in entries]
        certain = all(file.complete for file in found)
        if any(file.skipped for file in found) and (symbol.of_default or symbol.name == "default"):
            return State.UNKNOWN
        if symbol.name == "default":
            # Everything but an ES module can be imported as a whole.
            provided = ["default" in file.names or not file.is_module for file in found]
            if all(provided):
                return State.EXISTS
            # If only some files have it, it depends on the environment.
            return State.UNKNOWN if any(provided) or not certain else State.MISSING
        if symbol.of_default and any(f.is_module or "default" in f.names for f in found):
            return State.UNKNOWN  # A member of some other object.
        if any(symbol.name in file.names for file in found):
            # Some builds of a package may lack what others have, such as that for React's
            # server components, which has to be asked for.
            usual = self._usual_entries(subpath)
            lacking = (
                f.complete and not f.foreign and symbol.name not in f.names
                for entry, f in zip(entries, found, strict=True)
                if not usual or entry in usual
            )
            return State.UNKNOWN if any(lacking) else State.EXISTS
        if any(symbol.name in file.unsure for file in found):
            return State.UNKNOWN
        if symbol.name in INHERITED and any(not f.is_module for f in found):
            return State.UNKNOWN
        foreign = {f for file in found for f in file.foreign}
        if len(foreign) > MAX_FOREIGN:
            return State.UNKNOWN
        answers = [self._foreign_state(f, symbol.name, depth) for f in sorted(foreign)]
        if State.EXISTS in answers:
            return State.EXISTS
        if any(not f.is_module for f in found) and self._is_set_on_objects(symbol.name):
            return State.UNKNOWN
        if certain and all(answer is State.MISSING for answer in answers):
            return State.MISSING
        return State.MISSING if self._never_mentions(symbol.name) else State.UNKNOWN

    def _is_set_on_objects(self, name: str) -> bool:
        """Whether something like ``this.name = ...`` is there; ``this`` may be the module.

        What is set on a prototype belongs to objects, and those are never understood here.
        """
        if name not in self._set_on_objects:
            word = re.escape(name.encode())
            pattern = re.compile(
                rb"(?<!\bexports)(?<!\.prototype)\.%b\s*(?:\|\||&&|\?\?)?=(?!=)" % word
            )
            on_prototype = re.compile(rb"\.prototype\.%b\s*=(?!=)" % word)
            self._set_on_objects[name] = any(
                data
                and (pattern.search(data) or (b"__proto__" in data and on_prototype.search(data)))
                for path, data in self.files.items()
                if path.endswith(SCRIPTS)
            )
        return self._set_on_objects[name]

    def _foreign_state(self, specifier: str, name: str, depth: int) -> State:
        key = specifier, name, depth
        if key not in self._foreign_states:
            self._foreign_states[key] = State.UNKNOWN  # In case it leads back here.
            package = self._dependency(package_name(specifier)) if depth < MAX_DEPTH else None
            if package:
                state = package._state(JsSymbol(specifier, name), depth + 1)
                self._foreign_states[key] = state
        return self._foreign_states[key]

    def _dependency(self, name: str) -> JsPackage | None:
        """The release of a package that this one would use when installed today."""
        for section in ("dependencies", "peerDependencies"):
            declared = self.manifest.get(section)
            if isinstance(declared, dict) and isinstance(declared.get(name), str):
                return self.resolver(name, declared[name])
        return None

    def _never_mentions(self, name: str, depth: int = 0) -> bool:
        """Whether no file has the name, and nothing can add names that no file has."""
        key = name, depth
        if key not in self._mentions:
            self._mentions[key] = False
            self._mentions[key] = self._search(name, depth)
        return self._mentions[key]

    def _search(self, name: str, depth: int) -> bool:
        if self._open or depth > MAX_DEPTH or len(self._foreign) > MAX_FOREIGN:
            return False
        word = name.encode()
        pattern = re.compile(rb"(?<![\w$])" + re.escape(word) + rb"(?![\w$])")
        if any(word in data and pattern.search(data) for data in self._scripts):
            return False
        dependencies = (self._dependency(foreign) for foreign in self._foreign)
        return all(d and d._never_mentions(name, depth + 1) for d in dependencies)

    # -- finding files -----------------------------------------------------

    def _entries(self, subpath: str) -> tuple[State, list[str]]:
        """The files that an import may load, depending on the environment."""
        exports = self.manifest.get("exports")
        if exports is not None:
            targets = list(_targets(_select(exports, subpath)))[:MAX_ENTRIES]
            files = [
                f
                for t in targets
                if (f := posixpath.normpath(t)) in self.files and not f.endswith(TYPES)
            ]
            if files:
                # TypeScript is for tools that know this package, such as its own tests.
                scripts = [f for f in files if not f.endswith((".ts", ".tsx", ".mts", ".cts"))]
                return State.EXISTS, scripts or files
            # Older tools ignore "exports" and load the file.
            certain = not targets and subpath and not self._on_disk(subpath)
            return (State.MISSING if certain else State.UNKNOWN), []
        if subpath:
            single = self._resolve(subpath)
            if single:
                return State.EXISTS, [single]
            return (State.UNKNOWN if self._on_disk(subpath) else State.MISSING), []
        declared = [self.manifest.get(key) for key in ("main", "module", "browser")]
        resolved = [self._resolve(d) for d in declared if isinstance(d, str)]
        files = [file for file in resolved if file]
        if not files and (index := self._resolve("index")):
            files = [index]
        return (State.EXISTS if files else State.UNKNOWN), list(dict.fromkeys(files))

    def _usual_entries(self, subpath: str) -> set[str]:
        """The files that are loaded without asking for a special environment."""
        targets = _targets(_select(self.manifest.get("exports"), subpath), ("react-server",))
        return {posixpath.normpath(t) for t in targets}

    def _on_disk(self, path: str) -> bool:
        path = posixpath.normpath(path)
        return any(f == path or f.startswith((path + ".", path + "/")) for f in self.files)

    def _resolve(self, path: str) -> str | None:
        path = posixpath.normpath(path)
        for extension in EXTENSIONS:
            if path + extension in self.files:
                return path + extension
        if path not in self._mains:
            main = self._manifest(posixpath.join(path, "package.json")).get("main")
            self._mains[path] = main if isinstance(main, str) else None
        for index in (self._mains[path], "index"):
            if index is None:
                continue
            for extension in EXTENSIONS:
                file = posixpath.normpath(posixpath.join(path, index)) + extension
                if file in self.files:
                    return file
        return None

    # -- reading exports ---------------------------------------------------

    def _exports(self, entry: str) -> _File:
        """The names that a file exports, including those of files that it re-exports."""
        if entry not in self._exported:
            self._exported[entry] = self._all_exports(entry)
        return self._exported[entry]

    def _all_exports(self, entry: str) -> _File:
        found = _File(is_module=self._file(entry).is_module)
        pending = [(entry, False)]
        seen = set()
        while pending:
            path, starred = pending.pop()
            if path in seen:
                continue
            seen.add(path)
            if len(seen) > MAX_FOLLOWED:
                found.complete = False
                break
            file = self._file(path)
            found.names |= file.names - {"default"} if starred else file.names
            found.unsure |= file.unsure
            found.complete &= file.complete
            found.skipped |= file.skipped
            if not file.is_module and not file.annotated and found.complete:
                found.complete = not self._is_changed(path) and not self._gets_this(path)
            for star in file.stars:
                target = None
                if star.startswith("."):
                    target = self._resolve(posixpath.join(posixpath.dirname(path), star))
                if target:
                    # "module.exports = require()" passes everything on.
                    pending.append((target, file.is_module))
                elif star.startswith("."):
                    found.complete = False
                else:
                    found.foreign.add(star)
        return found

    def _gets_this(self, path: str) -> bool:
        """Whether functions of other files, exported by this one, may add to ``this``."""
        for found in PASSED_ON.finditer(self.files.get(path) or b""):
            target = self._resolve(_join(path, found[1].decode("utf-8", "replace")))
            if not target or not target.endswith(SCRIPTS) or b"this" not in (
                self.files.get(target) or b""
            ):  # fmt: skip
                continue
            if target not in self._using_this:
                tokens = self._tokenize(target)
                self._using_this[target] = tokens is None or uses_this(tokens)
            if self._using_this[target]:
                return True
        return False

    def _is_changed(self, path: str) -> bool:
        """Whether another file may add to what a CommonJS module exports."""
        if path not in self._changed:
            users = self._find_users()
            self._changed[path] = users is None or any(
                self._may_change(user, path) for user in users.get(path, ())
            )
        return self._changed[path]

    def _find_users(self) -> dict[str, set[str]] | None:
        """Which files load each file, or None if that cannot be told."""
        if self._users is None:
            self._users = {}
            loads = 0
            for path, data in self.files.items():
                if not path.endswith(SCRIPTS) or path.endswith(TYPES):
                    continue
                unnamed = data is not None and UNNAMED.search(data)
                if data is None or (unnamed and self._changes_unnamed(path)):
                    self._users = {"": set()}
                    break
                for found in PATHS.finditer(data):
                    loads += 1
                    if loads > MAX_LOADS:
                        break
                    target = self._resolve(_join(path, found[1].decode("utf-8", "replace")))
                    if target:
                        self._users.setdefault(target, set()).add(path)
                if loads > MAX_LOADS:
                    self._users = {"": set()}
                    break
        return None if "" in self._users else self._users

    def _tokenize(self, path: str) -> Tokens | None:
        """The tokens of a file, or None if they are not reliable or it would take too long."""
        if self._reliable.get(path) is False:
            return None
        key = self._number, path
        tokens = TOKENS.get(key)
        if tokens is None:
            data = self.files[path] or b""
            if path in self._reliable:
                self._tokenized_again += len(data)
            else:
                self._tokenized += len(data)
            if self._tokenized > MAX_TOKENIZED or self._tokenized_again > MAX_TOKENIZED_AGAIN:
                return None
            tokens = tokenize(data.decode("utf-8", "replace"))
            self._reliable[path] = tokens.reliable
            if not tokens.reliable:
                return None
            TOKENS.add(key, tokens)
        return tokens

    def _changes_unnamed(self, path: str) -> bool:
        tokens = self._tokenize(path)
        return tokens is None or changes_unnamed(tokens)

    def _may_change(self, user: str, path: str) -> bool:
        is_default = b"__esModule" not in (self.files[path] or b"")
        if not is_default and b"__esModule" in (self.files[user] or b""):
            return False  # Both were ES modules, which cannot change each other.
        tokens = self._tokenize(user)
        if tokens is None:
            return True
        if user not in self._loads:
            self._loads[user] = {}
            for index, token in enumerate(tokens):
                if token.kind == "string" and token.value.startswith("."):
                    target = self._resolve(_join(user, token.value))
                    if target:
                        self._loads[user].setdefault(target, []).append(index)
        return any(changes(tokens, i, is_default) for i in self._loads[user].get(path, ()))

    def _file(self, path: str) -> _File:
        if path not in self._read:
            data = self.files.get(path)
            if data is None or not path.endswith(SCRIPTS):
                self._read[path] = _File(complete=False)
            elif self._read_bytes + len(data) > MAX_READ:
                self._read[path] = _File(complete=False, skipped=True)
            else:
                self._read_bytes += len(data)
                self._read[path] = _read_exports(data)
        return self._read[path]


def _join(path: str, target: str) -> str:
    return posixpath.join(posixpath.dirname(path), target)


def _select(exports: Any, subpath: str) -> Any:
    """The part of the "exports" field that is responsible for ``subpath``."""
    if not isinstance(exports, dict) or not any(str(k).startswith(".") for k in exports):
        exports = {".": exports}
    key = f"./{subpath}" if subpath else "."
    if key in exports and "*" not in key:
        return exports[key]
    best: tuple[int, Any] = (-1, None)
    for pattern, target in exports.items():
        before, star, after = pattern.partition("*")
        if not star and pattern.endswith("/"):
            before, star = pattern, "/"
        if star and key.startswith(before) and key.endswith(after) and len(before) > best[0]:
            middle = key[len(before) : len(key) - len(after)]
            if middle:
                best = len(before), _fill(target, middle, star == "/")
    return best[1]


def _fill(target: Any, middle: str, folder: bool) -> Any:
    if isinstance(target, str):
        if len(target) > MAX_TARGET:
            return ""
        return target + middle if folder else target.replace("*", middle)
    if isinstance(target, list):
        return [_fill(t, middle, folder) for t in target]
    if isinstance(target, dict):
        return {k: _fill(t, middle, folder) for k, t in target.items()}
    return None


def _targets(target: Any, without: tuple[str, ...] = ()) -> Iterator[str]:
    if isinstance(target, str):
        yield target
    elif isinstance(target, list):
        for item in target:
            yield from _targets(item, without)
    elif isinstance(target, dict):
        for condition, item in target.items():
            if not condition.startswith("types") and condition not in without:
                yield from _targets(item, without)


def _read_exports(data: bytes) -> _File:
    tokens = tokenize(data.decode("utf-8", "replace"))
    file = _File()
    depth = 0
    for index, token in enumerate(tokens):
        if token.kind == "sign":
            if token.text in "([{":
                depth += 1
            elif token.text in ")]}":
                depth -= 1
        elif depth == 0 and token.kind == "name" and token.text in ("import", "export"):
            after = tokens[index + 1].text if index + 1 < len(tokens) else ""
            before = tokens[index - 1].text if index else ""
            if _is_only_type(tokens, index):
                continue  # Flow has these in CommonJS files, too.
            if after not in ("(", ".", ":", "=", ",") and before not in (".", "?."):
                file.is_module = True
                if token.text == "export":
                    _read_export(tokens, index + 1, file)
    file.complete &= tokens.reliable
    if not file.is_module:
        found = read_commonjs(tokens, bool(BUNDLED.search(data)))
        file.names = found.names
        file.stars = found.stars
        file.unsure = found.unsure
        file.complete = found.complete
        file.annotated = found.annotated
    return file


def _is_only_type(tokens: Tokens, index: int) -> bool:
    """``import typeof X from``, ``import type { X } from`` or ``export type``."""
    after = [t.text for t in tokens[index + 1 : index + 3]]
    if len(after) < 2 or after[0] not in ("type", "typeof"):
        return False
    return after[1] not in ("from", ",", "=", ";")


def _read_export(tokens: Tokens, index: int, file: _File) -> None:
    def text(offset: int) -> str:
        return tokens[index + offset].text if index + offset < len(tokens) else ""

    match text(0):
        case "default":
            file.names.add("default")
        case "*" if text(1) == "as":
            file.names.add(text(2))
        case "*":
            source = tokens[index + 2] if text(1) == "from" and index + 2 < len(tokens) else None
            if source and source.kind == "string":
                file.stars.append(source.value)
            else:
                file.complete = False
        case "{":
            file.names.update(name for _, name, _ in names_in_braces(tokens, index))
        case "function" | "class":
            file.names.add(text(2) if text(1) == "*" else text(1))
        case "async":
            file.names.add(text(3) if text(2) == "*" else text(2))
        case "const" | "let" | "var":
            _read_variables(tokens, index + 1, file)
        # What follows is TypeScript.
        case "enum" | "namespace":
            file.names.add(text(1))
        case "abstract":
            file.names.add(text(2))
        case "type" | "interface" | "declare":
            pass  # Nothing that exists at runtime.
        case _:
            file.complete = False


def _read_variables(tokens: Tokens, index: int, file: _File) -> None:
    if index < len(tokens) and tokens[index].kind != "name":
        file.complete = False  # export const { a, b } = ...
        return
    expects_name = True
    while index < len(tokens):
        token = tokens[index]
        if expects_name and token.kind == "name":
            file.names.add(token.text)
            expects_name = False
        elif token.text in ("(", "[", "{"):
            index = closing(tokens, index)
        elif token.text == ",":
            expects_name = True
        elif token.text == ";":
            return
        elif token.kind == "name" and token.text in ("export", "import", "const", "let", "var"):
            after = tokens[index + 1].text if index + 1 < len(tokens) else ""
            # But go on after x.const, import("x") and import.meta.
            if tokens[index - 1].text not in (".", "?.") and after not in ("(", "."):
                return
        index += 1
