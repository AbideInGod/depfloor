"""Work out which class or function a name in a PHP file stands for."""

from __future__ import annotations

from dataclasses import dataclass, field

from .tokens import Tokens

# Names that always mean something in PHP itself.
RESERVED = {
    "self", "static", "parent", "null", "true", "false", "array", "callable", "string", "int",
    "float", "bool", "iterable", "object", "mixed", "void", "never", "class",
}  # fmt: skip


@dataclass
class Scope:
    """The namespace and the imports that apply at some point of a file."""

    namespace: str = ""
    classes: dict[str, str] = field(default_factory=dict)  # lower-case alias -> full name
    functions: dict[str, str] = field(default_factory=dict)

    def resolve(self, name: str) -> str:
        """The full name of a class, without a backslash in front."""
        if name.startswith("\\"):
            return name[1:]
        first, separator, rest = name.partition("\\")
        if first.lower() == "namespace" and separator:
            return self._inside(rest)
        if first.lower() in self.classes:
            return self.classes[first.lower()] + separator + rest
        return self._inside(name)

    def resolve_function(self, name: str) -> str:
        if "\\" in name:
            return self.resolve(name)
        # Without an import, PHP also looks for a function that is in no namespace.
        return self.functions.get(name.lower(), name)

    def _inside(self, name: str) -> str:
        return f"{self.namespace}\\{name}" if self.namespace else name


def read_import(tokens: Tokens, index: int, scope: Scope) -> int:
    """Read ``use A\\B, C as D;`` or ``use A\\{B, function c};`` and return where it ends."""
    end = index + 1
    while end < len(tokens.items) and tokens.text(end) != ";":
        end += 1
    position, kind, prefix = index + 1, "class", ""
    group_kind = "class"
    while position < end:
        text = tokens.text(position)
        if text.lower() in ("function", "const") and tokens.kind(position + 1) == "name":
            kind = text.lower()
            if not prefix:
                group_kind = kind
        elif text == "{":
            prefix = tokens.text(position - 2).strip("\\") + "\\"
            kind = group_kind
        elif tokens.kind(position) == "name" and tokens.text(position + 1) != "\\":
            name = prefix + text.strip("\\")
            alias = name.rpartition("\\")[2]
            if tokens.text(position + 1).lower() == "as":
                alias = tokens.text(position + 2)
                position += 2
            if kind == "class":
                scope.classes[alias.lower()] = name
            elif kind == "function":
                scope.functions[alias.lower()] = name
            kind = group_kind
        position += 1
    return end
