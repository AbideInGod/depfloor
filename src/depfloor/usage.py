"""Find which third-party symbols a source file needs at runtime."""

from __future__ import annotations

import ast
import re
import warnings
from collections.abc import Iterable, Iterator, Set
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import notebook
from .api import AENTER, CALL, ENTER, Call, Symbol, count_tokens, dotted, is_type_checking, names_in
from .files import read_source

MAX_TOKENS = 1_000_000  # Parsing takes up to about 1 kB of memory for each.
IGNORE_COMMENT = re.compile(r"#\s*depfloor:\s*ignore\b")
# Conditions that suggest the author already handles several versions.
GUARD = re.compile(
    r"hasattr|getattr|version|\bHAS_|_V\d|\bPY\d|INSTALLED|AVAILABLE|signature",
    re.IGNORECASE,
)
GUARD_ERRORS = {
    "ImportError", "ModuleNotFoundError", "AttributeError", "TypeError", "Exception",
    "BaseException",
}  # fmt: skip
FLAG_ERRORS = {"ImportError", "ModuleNotFoundError", "AttributeError"}
Function = ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda


@dataclass(frozen=True)
class Usage:
    symbol: Any  # Symbol, or what another language uses instead
    path: Path
    line: int
    column: int
    guarded: bool = False  # the author handles its absence, or told us to ignore it
    cell: int = 0  # of a notebook, where ``line`` starts anew in each


@dataclass(frozen=True)
class Made:
    """An instance of the class at ``path``, which is looked up when it is needed."""

    path: tuple[str, ...]
    entered: str | None = None  # ENTER or AENTER, if it is what `with` gives


@dataclass
class Self:
    """The first parameter of a method, with what the class assigns to its attributes."""

    members: dict[str, Symbol | None]


Bound = Symbol | Made | Self | None


@dataclass
class Scope:
    """Names bound in one scope; ``None`` means bound to something else."""

    names: dict[str, Bound] = field(default_factory=dict)
    is_class: bool = False
    members: dict[str, Symbol | None] = field(default_factory=dict)  # of a class

    def bind(self, name: str, symbol: Bound) -> None:
        if name in self.names and self.names[name] != symbol:
            symbol = None
        self.names[name] = symbol


def _parse(source: bytes, path: Path) -> ast.Module:
    if count_tokens(source) > MAX_TOKENS:
        raise ValueError("the file is too large")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return ast.parse(source, str(path))


def _source(path: Path) -> tuple[bytes, notebook.Notebook | None]:
    if path.suffix != notebook.SUFFIX:
        return read_source(path), None
    found = notebook.read(path)
    return found.source.encode("utf-8", "replace"), found


def find_flags(path: Path) -> set[str]:
    """Global names that say which version is installed, such as ``NEW = VERSION >= (2, 0)``.

    Raises ``SyntaxError`` or ``ValueError`` if the file cannot be parsed.
    """
    return _flags(_parse(_source(path)[0], path))


def _flags(tree: ast.Module) -> set[str]:
    flags: set[str] = set()
    for node in _local_nodes(tree.body):
        match node:
            case (
                ast.Assign(targets=[ast.Name(id=name)], value=value)
                | ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value)
            ) if _is_version_test(value):
                flags.add(name)
            case ast.ExceptHandler(type=ast.expr() as caught) if FLAG_ERRORS & set(
                names_in(caught)
            ):
                # try: import lib; NEW = True
                # except ImportError: NEW = False
                for stmt in node.body:
                    match stmt:
                        case ast.Assign(
                            targets=[ast.Name(id=name)], value=ast.Constant(value=bool())
                        ):
                            flags.add(name)
    return flags


def _is_version_test(value: ast.expr) -> bool:
    match value:
        case ast.Call(func=ast.Name(id="bool"), args=[inner]) | ast.UnaryOp(operand=inner):
            return _is_version_test(inner)
        case ast.Call(func=ast.Name(id="hasattr")):
            return True
        case ast.Compare() | ast.BoolOp():
            return bool(GUARD.search(ast.unparse(value)))
    return False


def _visible_flags(tree: ast.Module, everywhere: Set[str]) -> tuple[set[str], set[str]]:
    """Names of flags in this file, and names of modules that may contain flags."""
    imported: set[str] = set()
    modules: set[str] = set()
    assigned: set[str] = set()
    parameters: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                name = (alias.asname or alias.name).split(".")[0]
                is_flag = isinstance(node, ast.ImportFrom) and alias.name in everywhere
                (imported if is_flag else modules).add(name)
        elif isinstance(node, ast.arg):
            parameters.add(node.arg)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            assigned.add(node.id)
    return ((imported - assigned) | _flags(tree)) - parameters, modules - assigned - parameters


def find_usages(path: Path, flags: Set[str] = frozenset()) -> list[Usage]:
    """``flags`` are what ``find_flags`` found in all files of the project.

    Raises ``SyntaxError`` or ``ValueError`` if the file cannot be parsed.
    """
    source, cells = _source(path)
    usages = find_in(source, path, flags)
    if cells is None:
        return usages
    places = [cells.place(u.line) for u in usages]
    return [replace(u, cell=c, line=n) for u, (c, n) in zip(usages, places, strict=True)]


def find_in(source: bytes, path: Path, flags: Set[str] = frozenset()) -> list[Usage]:
    """Like ``find_usages``, for code that need not be in the file yet."""
    finder = _Finder(path, _parse(source, path), flags)
    lines = re.split(r"\r\n|\r|\n", source.decode("utf-8", "replace"))
    ignored = {number for number, line in enumerate(lines, 1) if IGNORE_COMMENT.search(line)}
    return [replace(u, guarded=True) if u.line in ignored else u for u in finder.usages]


def _import_targets(node: ast.Import | ast.ImportFrom) -> Iterator[tuple[str, Symbol]]:
    if isinstance(node, ast.Import):
        for alias in node.names:
            parts = tuple(alias.name.split("."))
            yield ((alias.asname, Symbol(parts)) if alias.asname else (parts[0], Symbol(parts[:1])))
    elif not node.level and node.module:
        for alias in node.names:
            if alias.name != "*":
                symbol = Symbol(tuple(node.module.split(".")), (alias.name,))
                yield alias.asname or alias.name, symbol


def _local_nodes(roots: Iterable[ast.AST]) -> Iterator[ast.AST]:
    """Walk without entering nested scopes; the nested definitions are included."""
    stack = list(roots)
    while stack:
        node = stack.pop()
        if is_type_checking(node):
            stack.extend(node.orelse)
            continue
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        stack.extend(ast.iter_child_nodes(node))


def _annotated(node: ast.expr | None) -> Made | None:
    """The class in an annotation such as ``lib.Client | None``."""
    match node:
        case ast.Constant(value=str() as text):
            try:
                return _annotated(ast.parse(text, mode="eval").body)
            except (SyntaxError, ValueError):
                return None
        case ast.BinOp(op=ast.BitOr(), left=left, right=ast.Constant(value=None)):
            return _annotated(left)
        case ast.BinOp(op=ast.BitOr(), left=ast.Constant(value=None), right=right):
            return _annotated(right)
        case ast.Subscript(value=wrapper, slice=inner) if path := dotted(wrapper):
            if path[-1] == "Optional":
                return _annotated(inner)
            if path[-1] == "Annotated" and isinstance(inner, ast.Tuple) and inner.elts:
                return _annotated(inner.elts[0])
        case ast.Name() | ast.Attribute() if path := dotted(node):
            return Made(path)
    return None


def _declared(kind: ast.expr, value: ast.expr | None) -> Made | None:
    """The class of a variable with an annotation. The value may be of a subclass."""
    made, annotated = _made(value), _annotated(kind)
    is_other = made and made != annotated and made.path[-1][:1].isupper()
    return None if is_other else annotated or made


def _made(value: ast.expr | None) -> Made | None:
    """What an expression such as ``lib.Client()`` makes, if it is a class."""
    if isinstance(value, ast.Await):
        return None
    path = dotted(value.func) if isinstance(value, ast.Call) else None
    return Made(path) if path else None


def _entered(node: ast.With | ast.AsyncWith) -> Iterator[tuple[ast.expr, Made]]:
    for item in node.items:
        made = _made(item.context_expr)
        if made and item.optional_vars:
            entered = ENTER if isinstance(node, ast.With) else AENTER
            yield item.optional_vars, replace(made, entered=entered)


def _scope(body: Iterable[ast.AST], args: ast.arguments | None = None) -> Scope:
    scope = Scope()
    if args:
        every = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
        for arg in every:
            if arg:
                is_one = arg not in (args.vararg, args.kwarg)
                scope.bind(arg.arg, _annotated(arg.annotation) if is_one else None)
    outer: set[str] = set()
    last_star = 0
    imported_at: dict[str, int] = {}
    fallbacks: set[ast.AST] = set()
    for node in _local_nodes(body):
        if node in fallbacks:
            continue
        match node:
            case ast.Import() | ast.ImportFrom():
                for name, symbol in _import_targets(node):
                    scope.bind(name, symbol)
                    imported_at[name] = node.lineno
                if any(alias.name == "*" for alias in node.names):
                    last_star = max(last_star, node.lineno)
                if isinstance(node, ast.ImportFrom) and node.level:
                    for alias in node.names:
                        scope.bind(alias.asname or alias.name, None)
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                scope.bind(node.name, None)
            case ast.Assign(value=ast.Constant(value=None), targets=targets):
                # `lib = None` after a failed import does not make `lib` something else.
                fallbacks.update(targets)
            case ast.Assign(value=value, targets=[ast.Name(id=name) as target]) if made := _made(
                value
            ):
                scope.bind(name, made)
                fallbacks.add(target)
            case ast.AnnAssign(target=ast.Name(id=name) as target, annotation=kind, value=value):
                scope.bind(name, _declared(kind, value))
                fallbacks.add(target)
            case ast.With() | ast.AsyncWith():
                for variable, made in _entered(node):
                    if isinstance(variable, ast.Name):
                        scope.bind(variable.id, made)
                        fallbacks.add(variable)
            case ast.Name(ctx=ast.Store() | ast.Del()):
                scope.bind(node.id, None)
            case ast.ExceptHandler(name=str() as name):
                scope.bind(name, None)
            case ast.MatchAs(name=str() as name) | ast.MatchStar(name=str() as name):
                scope.bind(name, None)
            case ast.MatchMapping(rest=str() as name):
                scope.bind(name, None)
            case ast.Global() | ast.Nonlocal():
                outer.update(node.names)
    for name in outer:
        scope.names[name] = None
    for name, line in imported_at.items():
        if line < last_star:  # The star import may have replaced it.
            scope.names[name] = None
    return scope


def _self_name(node: ast.AST) -> str | None:
    """The name of ``self`` in a method."""
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None
    if any(
        (dotted(d) or ("",))[-1] in ("staticmethod", "classmethod") for d in node.decorator_list
    ):
        return None
    positional = [*node.args.posonlyargs, *node.args.args]
    return positional[0].arg if positional else None


class _Finder(ast.NodeVisitor):
    def __init__(self, path: Path, tree: ast.Module, flags: Set[str]) -> None:
        self.path = path
        self.everywhere = flags
        self.flags, self.modules = _visible_flags(tree, flags)
        self.usages: list[Usage] = []
        self.guarded = 0
        # Attributes that this file sets itself, and what may also be a subclass.
        self.stored = {
            n.attr
            for n in ast.walk(tree)
            if isinstance(n, ast.Attribute) and not isinstance(n.ctx, ast.Load)
        }
        self.narrowed = {
            dotted(n.args[0])
            for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and n.args
            and (dotted(n.func) or ("",))[-1] in ("isinstance", "issubclass", "cast", "type")
        } | {dotted(n.subject) for n in ast.walk(tree) if isinstance(n, ast.Match)}
        self.narrowed |= {
            (name,) for n in ast.walk(tree) if isinstance(n, ast.Nonlocal) for name in n.names
        }
        # Attributes that code sets on something that is not called "self".
        self.replaced = {
            n.attr
            for n in ast.walk(tree)
            if isinstance(n, ast.Attribute)
            and not isinstance(n.ctx, ast.Load)
            and dotted(n.value) not in (("self",), ("cls",))
        }
        self.scopes = [_scope(tree.body)]
        for node in ast.walk(tree):
            if isinstance(node, ast.Global):
                self.scopes[0].names.update(dict.fromkeys(node.names))
        self.lazy_annotations = any(
            isinstance(s, ast.ImportFrom)
            and s.module == "__future__"
            and any(a.name == "annotations" for a in s.names)
            for s in tree.body
        )
        self._block(tree.body)

    # -- recording ---------------------------------------------------------

    def _record(self, symbol: Symbol, node: ast.expr | ast.stmt | ast.alias) -> None:
        position = node.lineno, node.col_offset + 1
        self.usages.append(Usage(symbol, self.path, *position, bool(self.guarded)))

    def _symbol(self, node: ast.expr) -> Symbol | None:
        match node:
            case ast.Name(id=name):
                found = self._bound(name)
                return found if isinstance(found, Symbol) else None
            case ast.Attribute(value=ast.Name(id=name), attr=attr) if isinstance(
                found := self._bound(name), Self
            ):
                unclear = (name, attr) in self.narrowed or attr in self.replaced
                return None if unclear else found.members.get(attr)
            case ast.Attribute(value=value, attr=attr):
                base = self._symbol(value)
                if base and CALL in base.attrs and attr in self.stored:
                    return None
                return base and Symbol(base.module, (*base.attrs, attr))
            case ast.Call(func=function):
                base = self._symbol(function)
                return base and base.attrs and Symbol(base.module, (*base.attrs, CALL)) or None
        return None

    def _bound(self, name: str) -> Symbol | Self | None:
        for depth, scope in enumerate(reversed(self.scopes)):
            if (scope.is_class and depth) or name not in scope.names:
                continue
            found = scope.names[name]
            if not isinstance(found, Made):
                return found
            if (name,) in self.narrowed:
                return None
            # Look the class up where the variable is, but not in a loop like `x = x()`.
            scope.names[name] = None
            hidden = self.scopes[len(self.scopes) - depth :]
            del self.scopes[len(self.scopes) - depth :]
            symbol = self._instance(found)
            self.scopes += hidden
            scope.names[name] = found
            return symbol
        return None

    def _instance(self, made: Made) -> Symbol | None:
        value: ast.expr = ast.Name(made.path[0])
        for attr in made.path[1:]:
            value = ast.Attribute(value, attr)
        symbol = self._symbol(value)
        if not symbol or not symbol.attrs or CALL in symbol.attrs:
            return None
        entered = (made.entered,) if made.entered else ()
        return Symbol(symbol.module, (*symbol.attrs, CALL, *entered))

    def _members(self, node: ast.ClassDef, scope: Scope) -> dict[str, Symbol | None]:
        """What the attributes of ``self`` are, if every assignment agrees."""
        found: dict[str, Symbol | None] = {}

        def add(name: str, symbol: Symbol | None) -> None:
            found[name] = symbol if found.get(name, symbol) == symbol else None

        for name, bound in scope.names.items():
            if isinstance(bound, Made):
                add(name, self._instance(bound))
        for method in node.body:
            own = _self_name(method)
            if own is None or not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            self.scopes.append(_scope(method.body, method.args))
            known: set[ast.AST] = set()
            for child in ast.walk(method):
                pairs: list[tuple[ast.expr, Symbol | None]] = []
                match child:
                    case ast.Assign(targets=targets, value=ast.Constant(value=None)):
                        known.update(targets)
                    case ast.Assign(targets=[target], value=value):
                        pairs = [(target, self._value(value))]
                    case ast.AnnAssign(target=target, annotation=kind, value=value):
                        made = _declared(kind, value)
                        pairs = [(target, self._instance(made) if made else None)]
                    case ast.With() | ast.AsyncWith():
                        pairs = [(t, self._instance(m)) for t, m in _entered(child)]
                    case ast.Attribute(value=ast.Name(id=name), attr=attr) if (
                        name == own and child not in known and not isinstance(child.ctx, ast.Load)
                    ):
                        add(attr, None)
                for target, symbol in pairs:
                    match target:
                        case ast.Attribute(value=ast.Name(id=name), attr=attr) if name == own:
                            add(attr, symbol)
                            known.add(target)
            self.scopes.pop()
        return found

    def _value(self, value: ast.expr) -> Symbol | None:
        """What an attribute becomes, if it is an instance."""
        if made := _made(value):
            return self._instance(made)
        symbol = self._symbol(value) if isinstance(value, ast.Name) else None
        return symbol if symbol and CALL in symbol.attrs else None

    def _is_guard(self, test: ast.expr) -> bool:
        for node in ast.walk(test):
            if isinstance(node, ast.Name) and node.id in self.flags:
                return True
            if isinstance(node, ast.Attribute) and node.attr in self.everywhere:
                path = dotted(node)
                if path and path[0] in self.modules:
                    return True
        return bool(GUARD.search(ast.unparse(test)))

    # -- statements --------------------------------------------------------

    def _block(self, body: Iterable[ast.stmt]) -> None:
        raised = 0
        for stmt in body:
            self.visit(stmt)
            # `if not hasattr(x, "y"): return` guards everything after it.
            if (
                isinstance(stmt, ast.If)
                and self._is_guard(stmt.test)
                and isinstance(stmt.body[-1], (ast.Return, ast.Raise, ast.Continue, ast.Break))
            ):
                self.guarded += 1
                raised += 1
        self.guarded -= raised

    def generic_visit(self, node: ast.AST) -> None:
        for _, value in ast.iter_fields(node):
            if isinstance(value, list):
                if value and isinstance(value[0], ast.stmt):
                    self._block(value)
                else:
                    for item in value:
                        if isinstance(item, ast.AST):
                            self.visit(item)
            elif isinstance(value, ast.AST):
                self.visit(value)

    def _visit_guarded(self, node: ast.AST, guarded: bool) -> None:
        self.guarded += guarded
        self.generic_visit(node)
        self.guarded -= guarded

    def _visit_condition(self, node: ast.If | ast.IfExp | ast.While) -> None:
        self._visit_guarded(node, self._is_guard(node.test))

    visit_IfExp = visit_While = _visit_condition

    def visit_If(self, node: ast.If) -> None:
        if is_type_checking(node):
            self._block(node.orelse)
        else:
            self._visit_condition(node)

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        self._visit_guarded(node, self._is_guard(node))

    def visit_Try(self, node: ast.Try | ast.TryStar) -> None:
        caught = {
            name
            for handler in node.handlers
            for name in (names_in(handler.type) if handler.type else ["Exception"])
        }
        self._visit_guarded(node, bool(caught & GUARD_ERRORS))

    visit_TryStar = visit_Try

    def visit_With(self, node: ast.With | ast.AsyncWith) -> None:
        guarded = any(
            isinstance(i.context_expr, ast.Call)
            and (dotted(i.context_expr.func) or ("",))[-1] == "suppress"
            for i in node.items
        )
        self._visit_guarded(node, guarded)

    visit_AsyncWith = visit_With

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._record(Symbol(tuple(alias.name.split("."))), alias)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level or not node.module:
            return
        module = tuple(node.module.split("."))
        for alias in node.names:
            self._record(Symbol(module), alias)
            if alias.name != "*":
                self._record(Symbol(module, (alias.name,)), alias)

    # -- scopes ------------------------------------------------------------

    def _annotation(self, node: ast.expr | None) -> None:
        if node and not self.lazy_annotations:
            self.visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._annotation(node.annotation)
        if node.value:
            self.visit(node.value)

    def _visit_function(self, node: Function) -> None:
        args = node.args
        for default in (*args.defaults, *args.kw_defaults):
            if default:
                self.visit(default)
        if isinstance(node, ast.Lambda):
            self.scopes.append(_scope([node.body], args))
            self.visit(node.body)
        else:
            for decorator in node.decorator_list:
                self.visit(decorator)
            every = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
            for arg in every:
                self._annotation(arg.annotation if arg else None)
            self._annotation(node.returns)
            scope = _scope(node.body, args)
            own = _self_name(node) if self.scopes[-1].is_class else None
            if own and scope.names.get(own) is None:
                scope.names[own] = Self(self.scopes[-1].members)
            self.scopes.append(scope)
            self._block(node.body)
        self.scopes.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_Lambda = _visit_function

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for expr in (*node.decorator_list, *node.bases, *(k.value for k in node.keywords)):
            self.visit(expr)
        scope = _scope(node.body)
        scope.is_class = True
        scope.members = self._members(node, scope)
        self.scopes.append(scope)
        self._block(node.body)
        self.scopes.pop()

    # -- expressions -------------------------------------------------------

    def visit_Attribute(self, node: ast.Attribute) -> None:
        symbol = self._symbol(node) if isinstance(node.ctx, ast.Load) else None
        if not symbol:
            self.visit(node.value)
            return
        self._record(symbol, node)
        value: ast.expr = node
        while isinstance(value, ast.Attribute):
            value = value.value
        if not isinstance(value, ast.Name):  # lib.Client(option=1).get
            self.visit(value)

    def visit_Call(self, node: ast.Call) -> None:
        symbol = self._symbol(node.func)
        if symbol:
            for keyword in node.keywords:
                if keyword.arg:
                    called = Symbol(symbol.module, symbol.attrs, keyword.arg)
                    self._record(called, keyword.value)
            names = [keyword.arg for keyword in node.keywords]
            if None not in names and not any(isinstance(a, ast.Starred) for a in node.args):
                call = Call(len(node.args), frozenset(filter(None, names)))
                self._record(Symbol(symbol.module, symbol.attrs, call), node)
        self.generic_visit(node)
