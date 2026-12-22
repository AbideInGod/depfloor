"""Compare what depfloor knows about PHP packages with an independent parser.

It asks about every class, method, constant and static property that tree-sitter finds in an
old and the newest release of popular packages. PHP itself is not needed.

    uv run --with tree-sitter --with tree-sitter-php python benchmarks/php.py [package...]
"""

from __future__ import annotations

import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from typing import Any

from depfloor.api import State
from depfloor.php.package import Autoload, PhpPackage, PhpSymbol
from depfloor.php.registry import PhpRegistry
from depfloor.php.version import STABLE

PACKAGES = """
brick/math composer/composer composer/semver doctrine/collections doctrine/dbal doctrine/inflector
doctrine/lexer doctrine/orm doctrine/persistence egulias/email-validator fakerphp/faker
firebase/php-jwt guzzlehttp/guzzle guzzlehttp/promises guzzlehttp/psr7 illuminate/support
intervention/image laravel/framework laravel/prompts league/commonmark league/csv
league/flysystem league/uri mockery/mockery monolog/monolog myclabs/deep-copy nesbot/carbon
nette/utils nikic/php-parser nunomaduro/collision nyholm/psr7 phpoffice/phpspreadsheet
phpunit/phpunit predis/predis psr/container psr/log psy/psysh ramsey/uuid sebastian/diff
sentry/sentry slim/slim spatie/laravel-permission stripe/stripe-php symfony/console
symfony/event-dispatcher symfony/finder symfony/form symfony/http-client symfony/http-foundation
symfony/http-kernel symfony/process symfony/routing symfony/string symfony/validator symfony/yaml
twig/twig vlucas/phpdotenv webmozart/assert
""".split()
DECLARATIONS = {
    "class_declaration": "class",
    "interface_declaration": "interface",
    "trait_declaration": "trait",
    "enum_declaration": "enum",
}


def read(package: PhpPackage) -> set[PhpSymbol]:
    """What tree-sitter finds in the files that Composer would load."""
    import tree_sitter
    import tree_sitter_php

    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_php.language_php()))
    found: set[PhpSymbol] = set()

    def text(node: Any) -> str:
        return node.text.decode("utf-8", "replace")

    def members(node: Any, name: str) -> None:
        body = node.child_by_field_name("body")
        for child in body.children if body else ():
            if child.type == "method_declaration":
                method = text(child.child_by_field_name("name"))
                found.add(PhpSymbol(name, method, "method"))
                parameters = child.child_by_field_name("parameters")
                for parameter in parameters.named_children if parameters else ():
                    variable = parameter.child_by_field_name("name")
                    if variable and parameter.type != "variadic_parameter":
                        keyword = text(variable).lstrip("&.$")
                        found.add(PhpSymbol(name, method, "method", keyword))
            elif child.type == "const_declaration":
                for item in child.named_children:
                    if item.type == "const_element":
                        found.add(PhpSymbol(name, text(item.named_children[0]), "constant"))
            elif child.type == "enum_case":
                case = text(child.child_by_field_name("name"))
                found.add(PhpSymbol(name, case, "constant"))
            elif child.type == "property_declaration":
                is_static = any(c.type == "static_modifier" for c in child.children)
                for item in child.named_children if is_static else ():
                    if item.type == "property_element":
                        variable = text(item.named_children[0])[1:]
                        found.add(PhpSymbol(name, variable, "property"))

    def walk(node: Any, path: str) -> None:
        namespace = ""
        for child in node.children:
            if child.type == "namespace_definition":
                declared = child.child_by_field_name("name")
                namespace = text(declared) if declared else ""
                body = child.child_by_field_name("body")
                if body:
                    declare(body, namespace, path)
            else:
                declare_one(child, namespace, path)

    def declare(node: Any, namespace: str, path: str) -> None:
        for child in node.children:
            declare_one(child, namespace, path)

    def declare_one(child: Any, namespace: str, path: str) -> None:
        if child.type in DECLARATIONS:
            name = f"{namespace}\\{text(child.child_by_field_name('name'))}".strip("\\")
            if package.autoload.loads(name, path):
                found.add(PhpSymbol(name))
                members(child, name)
        elif child.type == "function_definition" and path in package.autoload.files:
            # Other files with functions are not loaded unless some code includes them.
            name = f"{namespace}\\{text(child.child_by_field_name('name'))}".strip("\\")
            found.add(PhpSymbol(name, kind="function"))

    for path, data in package.files.items():
        if data:
            tree = parser.parse(data)
            if not tree.root_node.has_error:
                walk(tree.root_node, path)
    return found


def has_classes(autoload: Autoload) -> bool:
    return bool(autoload.psr4 or autoload.psr0 or autoload.classmap)


def measure(name: str) -> tuple[str, Counter[str], list[str]]:
    registry = PhpRegistry()
    releases = registry.releases(name)
    stable = [v for v in releases if v.stability >= STABLE and has_classes(releases[v].autoload)]
    if not stable:
        return name, Counter({"skipped": 1}), []
    old = next((v for v in stable if v.release[0] >= stable[-1].release[0] - 2), stable[0])
    packages = [registry.package(releases[v]) for v in (old, stable[-1])]
    names = [read(package) for package in packages]
    count: Counter[str] = Counter()
    wrong = []
    for here, there in ((0, 1), (1, 0)):
        for symbol in names[here]:
            state = packages[here].state(symbol)
            count[f"real: {state.value}"] += 1
            if state is State.MISSING:
                wrong.append(f"{symbol} is in {name} {(old, stable[-1])[here]}")
            if symbol not in names[there]:
                # It may have moved to a parent, so this can also exist.
                count[f"gone: {packages[there].state(symbol).value}"] += 1
    return name, count, wrong


def main() -> int:
    total: Counter[str] = Counter()
    failed = 0
    with ProcessPoolExecutor(max_workers=6) as pool:
        for name, count, wrong in pool.map(measure, sys.argv[1:] or PACKAGES):
            print(name, dict(sorted(count.items())))
            for line in wrong[:20]:
                print("    WRONG:", line)
            total += count
            failed += len(wrong)
    print("total", dict(sorted(total.items())))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
