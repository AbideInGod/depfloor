"""Whether the source of a Python function or class says that it is deprecated."""

from __future__ import annotations

import ast

Function = ast.FunctionDef | ast.AsyncFunctionDef
# Not FutureWarning, which is often about what a function will do, not about the function.
WARNINGS = {"DeprecationWarning", "PendingDeprecationWarning"}
# With other options, decorators of this name may only be about one argument.
OPTIONS = {
    "category", "stacklevel", "reason", "version", "action", "since", "message", "details",
    "deprecated_in", "removed_in", "current_version", "alternative", "removal", "addendum",
}  # fmt: skip
MAX_NOTE = 200


def note(node: ast.ClassDef | Function) -> str | None:
    """What it says, which may be nothing (""), or None if it is not surely deprecated."""
    for decorator in node.decorator_list:
        call = decorator if isinstance(decorator, ast.Call) else None
        if _last_name(call.func if call else decorator) in ("deprecated", "_deprecated"):
            if call and any(k.arg not in OPTIONS for k in call.keywords):
                return None
            return _text(call.args[:1] if call else [])
    if isinstance(node, ast.ClassDef):
        starts = [s for s in node.body if isinstance(s, ast.FunctionDef) and s.name == "__init__"]
        return _warning(starts[0]) if len(starts) == 1 else None
    return _warning(node)


def _warning(function: Function) -> str | None:
    """The warning that every call leads to, whatever it is given."""
    if function.decorator_list:
        return None  # Such as @overload, or a property.
    for stmt in function.body:
        match stmt:
            case ast.Expr(value=ast.Call() as call) if _last_name(call.func) == "warn":
                given = [*call.args[:2], *(k.value for k in call.keywords if k.arg == "category")]
                names = (_last_name(g.func if isinstance(g, ast.Call) else g) for g in given)
                if any(n in WARNINGS or n.endswith("DeprecationWarning") for n in names):
                    message = given[:1]
                    if message and isinstance(message[0], ast.Call):
                        message = message[0].args[:1]
                    return _text(message)
            case ast.Expr() | ast.Assign() | ast.AnnAssign() | ast.Import() | ast.ImportFrom():
                pass
            case _:
                return None  # What follows may depend on something.
    return None


def _last_name(node: ast.expr) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _text(nodes: list[ast.expr]) -> str:
    if nodes and isinstance(nodes[0], ast.Constant) and isinstance(nodes[0].value, str):
        return shorten(nodes[0].value)
    return ""


def shorten(text: str) -> str:
    """One line. A single word is no explanation, but usually a version."""
    text = " ".join(text[: 10 * MAX_NOTE].split())
    if " " not in text:
        return ""
    return text if len(text) <= MAX_NOTE else text[: MAX_NOTE - 3].rstrip() + "..."
