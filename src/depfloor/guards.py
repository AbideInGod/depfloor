"""Code to paste that works with the versions on both sides of a finding."""

from __future__ import annotations

import re
from typing import Any

from .api import CALL, Symbol
from .javascript.package import JsSymbol, package_name

IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*")


def guard(finding: Any) -> str:
    """Empty if there is no usual way, or if it is not known since when something exists."""
    if finding.kind not in ("too-new", "removed"):
        return ""
    symbol = finding.symbol
    is_python = all(u.path.suffix in (".py", ".pyi") for u in finding.usages)
    if isinstance(symbol, Symbol) and is_python:
        return _python(finding, symbol)
    if isinstance(symbol, JsSymbol):
        return _javascript(finding, symbol)
    return ""


def _python(finding: Any, symbol: Symbol) -> str:
    since = finding.boundary or finding.floor
    sign = "<" if finding.kind == "too-new" else ">="
    if not all(map(str.isidentifier, (*symbol.module, *(a for a in symbol.attrs if a != CALL)))):
        return ""
    if symbol.keyword is None and len(symbol.attrs) <= 1:
        module = ".".join(symbol.module)
        note = f"  # {finding.package} {sign} {since}" if since else ""
        name = symbol.attrs[0] if symbol.attrs else symbol.module[-1]
        if symbol.attrs:
            statement = f"from {module} import {name}"
        elif len(symbol.module) > 1:
            statement = f"from {'.'.join(symbol.module[:-1])} import {name}"
        else:
            statement = f"import {name}"
        if name == CALL:
            return ""
        return f"try:\n    {statement}\nexcept ImportError:{note}\n    {name} = None"
    if not since:
        return ""
    new = ">=" if finding.kind == "too-new" else "<"
    return (
        "from importlib.metadata import version\n"
        "from packaging.version import Version\n\n"
        f'if Version(version("{finding.package}")) {new} Version("{since}"):\n'
        f"    ...  # {symbol}\n"
        "else:\n"
        f"    ...  # what works with {finding.package} {finding.broken}"
    )


def _javascript(finding: Any, symbol: JsSymbol) -> str:
    name = symbol.name
    if not name or name == "default" or symbol.keyword or symbol.member or symbol.of_default:
        return ""
    if not IDENTIFIER.fullmatch(name) or re.search(r'["\\\n]', symbol.specifier):
        return ""
    words = re.findall(r"[A-Za-z0-9]+", package_name(symbol.specifier).rpartition("/")[2])
    local = "".join([*words[:1], *(w.capitalize() for w in words[1:])]) or "lib"
    if local == name or not IDENTIFIER.fullmatch(local):
        local = "library"
    since = finding.boundary or finding.floor
    sign = "<" if finding.kind == "too-new" else ">="
    note = f" // {finding.package} {sign} {since}" if since else ""
    return (
        f'import * as {local} from "{symbol.specifier}";\n\n'
        f'const {name} = "{name}" in {local} ? {local}.{name} : undefined;{note}'
    )
