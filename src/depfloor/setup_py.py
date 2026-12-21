"""Read the arguments of ``setup()`` from a setup.py without running it.

Only simple top-level statements are followed. Anything else that touches a list or a
dictionary makes it ``COMPUTED``, together with everything that shares it.
"""

from __future__ import annotations

import ast
import warnings
from collections.abc import Iterator
from typing import Any

MAX_ITEMS = 10_000
SETUP = {"setup", "setuptools.setup", "distutils.core.setup"}
# Built-in functions that change nothing and keep no reference to their arguments.
HARMLESS = {"dict", "len", "list", "open", "print", "set", "sorted", "str", "tuple"}
Scope = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


class Computed:
    """A value that only running the file would tell."""

    def __repr__(self) -> str:
        return "<computed>"


COMPUTED = Computed()


class Tuple(list[Any]):
    """Kept apart from a list because ``+=`` does not change it in place."""


def setup_arguments(source: bytes) -> dict[str, Any] | None:
    """The arguments of ``setup()``, or None unless there is exactly one call.

    Values that cannot be read are ``COMPUTED``, on their own or inside a list. So is
    the key ``**`` if there may be more arguments.
    Raises ``SyntaxError`` or ``ValueError`` if the file cannot be parsed.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tree = ast.parse(source)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and _is_setup(n)]
    if len(calls) != 1:
        return None
    reader = _Reader(tree)
    reader.run(tree.body)
    if reader.arguments is None:
        # The call is inside a function, for example. Then only its literals are known.
        reader.names.clear()
        reader.setup(calls[0])
    return reader.finish()


def _is_setup(call: ast.Call) -> bool:
    return isinstance(call.func, (ast.Name, ast.Attribute)) and ast.unparse(call.func) in SETUP


def _is_main(test: ast.expr) -> bool:
    return isinstance(test, ast.Compare) and ast.unparse(test) == "__name__ == '__main__'"


def _names(node: ast.AST) -> set[str]:
    return {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}


def _used_by_functions(tree: ast.Module) -> tuple[set[str], set[str]]:
    """Global names that functions and classes read, and those that they may rebind."""
    used: set[str] = set()
    rebound: set[str] = set()
    for scope in ast.walk(tree):
        if not isinstance(scope, Scope):
            continue
        loaded: set[str] = set()
        local: set[str] = set()
        for node in ast.walk(scope):
            if isinstance(node, ast.Global):
                rebound.update(node.names)
            elif isinstance(node, ast.arg):
                local.add(node.arg)
            elif isinstance(node, ast.arguments):
                for default in (*node.defaults, *node.kw_defaults):
                    used |= _names(default) if default else set()
            elif isinstance(node, ast.Name):
                (loaded if isinstance(node.ctx, ast.Load) else local).add(node.id)
        # Names in a class body can be read from outside before they are assigned.
        used |= loaded if isinstance(scope, ast.ClassDef) else loaded - local
    return used, rebound


def _containers(value: Any) -> Iterator[list[Any] | dict[Any, Any]]:
    """The value and everything inside it, each once, that can be changed in place."""
    seen: set[int] = set()
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, (list, dict)) and id(item) not in seen:
            seen.add(id(item))
            yield item
            stack.extend(item.values() if isinstance(item, dict) else item)


class _Reader:
    def __init__(self, tree: ast.Module) -> None:
        self.used, self.rebound = _used_by_functions(tree)
        self.names: dict[str, Any] = {}
        # Containers that may have changed, by identity; the values keep them alive.
        self.changed: dict[int, Any] = {}
        self.arguments: dict[str, Any] | None = None

    def finish(self) -> dict[str, Any] | None:
        if self.arguments is not None:
            for item in list(_containers(self.arguments)):
                for key, value in list(item.items() if isinstance(item, dict) else enumerate(item)):
                    item[key] = self.known(value)
        return self.arguments

    # -- what may have changed ---------------------------------------------

    def known(self, value: Any) -> Any:
        return COMPUTED if id(value) in self.changed else value

    def distrust(self, value: Any) -> None:
        self.changed.update((id(item), item) for item in _containers(value))

    def forget(self, node: ast.AST) -> None:
        """``node`` may do anything to the names in it."""
        for name in _names(node):
            self.distrust(self.names.get(name))
            self.names[name] = COMPUTED

    def bind(self, name: str, value: Any) -> None:
        if name in self.used:
            self.distrust(value)
        self.names[name] = COMPUTED if name in self.rebound else value

    # -- statements --------------------------------------------------------

    def run(self, body: list[ast.stmt]) -> None:
        for stmt in body:
            match stmt:
                case ast.Assign(targets=[ast.Name(id=name)], value=value):
                    self.bind(name, self.evaluate(value))
                case ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value):
                    self.bind(name, self.evaluate(value))
                case ast.Assign(
                    targets=[ast.Subscript(value=ast.Name(id=name), slice=key)], value=value
                ):
                    self.put(name, self.evaluate(key), self.evaluate(value))
                case ast.AugAssign(target=ast.Name(id=name), op=ast.Add(), value=value):
                    self.extend(name, self.evaluate(value))
                case ast.Expr(value=ast.Call() as call) if _is_setup(call):
                    self.setup(call)
                case ast.Expr(
                    value=ast.Call(
                        func=ast.Attribute(value=ast.Name(id=name), attr=method),
                        args=[argument],
                        keywords=[],
                    )
                ) if method in ("append", "extend", "update"):
                    self.method(name, method, self.evaluate(argument))
                case ast.If(test=test, body=inner) if _is_main(test):
                    self.run(inner)
                case ast.Import(names=aliases) | ast.ImportFrom(names=aliases):
                    for alias in aliases:
                        if alias.name == "*":
                            self.names = dict.fromkeys(self.names, COMPUTED)
                        self.names[(alias.asname or alias.name).split(".")[0]] = COMPUTED
                case ast.FunctionDef(name=name) | ast.ClassDef(name=name):
                    self.names[name] = COMPUTED
                case _:
                    self.forget(stmt)

    def setup(self, call: ast.Call) -> None:
        arguments: dict[str, Any] = {}
        for keyword in call.keywords:
            value = self.evaluate(keyword.value)
            if keyword.arg:
                arguments[keyword.arg] = value
            elif isinstance(value, dict):
                arguments |= value
            else:
                arguments["**"] = COMPUTED
        self.arguments = arguments

    def put(self, name: str, key: Any, value: Any) -> None:
        container = self.names.get(name)
        if isinstance(container, dict) and isinstance(key, str) and len(container) < MAX_ITEMS:
            container[key] = value
            if id(container) in self.changed:
                self.distrust(value)
        else:
            self.distrust(container)
            self.distrust(value)

    def extend(self, name: str, value: Any) -> None:
        current = self.known(self.names.get(name, COMPUTED))
        if isinstance(current, list) and not isinstance(current, Tuple):
            self.method(name, "extend", value)
        else:
            self.names[name] = self.add(current, value)

    def method(self, name: str, method: str, value: Any) -> None:
        container = self.names.get(name)
        if isinstance(container, list) and len(container) < MAX_ITEMS and method == "append":
            container.append(value)
        elif (
            isinstance(container, list)
            and isinstance(value, list)
            and method == "extend"
            and len(container) + len(value) <= MAX_ITEMS
        ):
            container.extend(list(value))
        elif isinstance(container, dict) and isinstance(value, dict) and method == "update":
            container.update(value)
        else:
            self.distrust(container)
        if id(container) in self.changed or not isinstance(container, (list, dict)):
            self.distrust(value)

    # -- expressions -------------------------------------------------------

    def evaluate(self, node: ast.expr) -> Any:
        if any(self.has_effects(child) for child in ast.walk(node)):
            self.forget(node)
        return self.value(node)

    def has_effects(self, node: ast.AST) -> bool:
        match node:
            case ast.Call(func=ast.Name(id=name)) if name in HARMLESS and name not in self.names:
                # The result may still share what is nested in the arguments.
                values = [self.names.get(n) for n in _names(node)]
                return any(len(list(_containers(v))) > 1 for v in values)
            case ast.Attribute(value=ast.Name(id=name)):
                return isinstance(self.names.get(name), (list, dict))
        return isinstance(node, (ast.Call, ast.NamedExpr, ast.Await))

    def add(self, left: Any, right: Any) -> Any:
        texts = isinstance(left, str) and isinstance(right, str)
        lists = isinstance(left, list) and isinstance(right, list)
        if not (texts or lists) or len(left) + len(right) > MAX_ITEMS:
            return COMPUTED
        return Tuple(left + right) if isinstance(left, Tuple) else left + right

    def value(self, node: ast.expr) -> Any:
        return self.known(self._value(node))

    def _value(self, node: ast.expr) -> Any:
        match node:
            case ast.Constant(value=value):
                return value
            case ast.Name(id=name):
                return self.names.get(name, COMPUTED)
            case ast.List(elts=items) | ast.Tuple(elts=items):
                found: list[Any] = Tuple() if isinstance(node, ast.Tuple) else []
                for item in items:
                    if isinstance(item, ast.Starred):
                        inner = self.value(item.value)
                        found += inner if isinstance(inner, list) else [COMPUTED]
                    else:
                        found.append(self.value(item))
                    if len(found) > MAX_ITEMS:
                        return COMPUTED
                return found
            case ast.Dict(keys=keys, values=values):
                result: dict[Any, Any] = {}
                for key, item in zip(keys, values, strict=True):
                    value = self.value(item)
                    if key is None and isinstance(value, dict):
                        result |= value
                    elif key is not None and isinstance(name := self.value(key), str):
                        result[name] = value
                    else:
                        self.distrust(result)
                        self.distrust(value)
                        return COMPUTED
                return result
            case ast.BinOp(left=left, op=ast.Add(), right=right):
                return self.add(self.value(left), self.value(right))
            case ast.JoinedStr(values=parts):
                text: Any = ""
                for part in parts:
                    plain = isinstance(part, ast.Constant) or (
                        isinstance(part, ast.FormattedValue)
                        and part.conversion == -1
                        and part.format_spec is None
                    )
                    inner = part.value if isinstance(part, ast.FormattedValue) else part
                    text = self.add(text, self.value(inner)) if plain else COMPUTED
                return text
            case ast.Subscript(value=container, slice=key):
                known, index = self.value(container), self.value(key)
                if isinstance(known, dict) and isinstance(index, str):
                    return known.get(index, COMPUTED)
            case ast.Call(func=ast.Name(id="dict"), args=[], keywords=keywords):
                if all(k.arg for k in keywords):
                    return {k.arg: self.value(k.value) for k in keywords}
            case ast.Call(func=ast.Name(id="list"), args=[argument], keywords=[]):
                known = self.value(argument)
                if isinstance(known, list):
                    return list(known)
        # Whatever this is, it may share the containers that it mentions.
        if not isinstance(node, (ast.Call, ast.Compare, ast.UnaryOp)):
            for name in _names(node):
                self.distrust(self.names.get(name))
        return COMPUTED
