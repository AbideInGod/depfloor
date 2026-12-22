"""Compare what depfloor knows about Go modules with an independent parser.

It asks about every exported name and struct field that tree-sitter finds in the newest
release of popular modules. Go itself is not needed.

    uv run --with tree-sitter --with tree-sitter-go python benchmarks/golang.py [module...]
"""

from __future__ import annotations

import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from typing import Any

from depfloor.api import State
from depfloor.golang.module import GoModule
from depfloor.golang.registry import GoRegistry
from depfloor.pinned import Name

MODULES = """
github.com/BurntSushi/toml github.com/alecthomas/kong github.com/charmbracelet/bubbletea
github.com/containerd/containerd/v2 github.com/davecgh/go-spew github.com/fatih/color
github.com/fsnotify/fsnotify github.com/gin-gonic/gin github.com/go-chi/chi/v5
github.com/go-playground/validator/v10 github.com/golang-jwt/jwt/v5 github.com/golang/protobuf
github.com/google/go-cmp github.com/google/uuid github.com/gorilla/mux
github.com/gorilla/websocket github.com/hashicorp/hcl/v2 github.com/jackc/pgx/v5
github.com/klauspost/compress github.com/labstack/echo/v4 github.com/mattn/go-sqlite3
github.com/mitchellh/mapstructure github.com/nats-io/nats.go github.com/pkg/errors
github.com/prometheus/client_golang github.com/redis/go-redis/v9 github.com/rs/zerolog
github.com/sirupsen/logrus github.com/spf13/cobra github.com/spf13/pflag github.com/spf13/viper
github.com/stretchr/testify github.com/urfave/cli/v2 go.etcd.io/bbolt go.opentelemetry.io/otel
go.uber.org/zap golang.org/x/crypto golang.org/x/net golang.org/x/sync golang.org/x/sys
golang.org/x/text golang.org/x/tools google.golang.org/grpc google.golang.org/protobuf
gopkg.in/yaml.v3 gorm.io/gorm k8s.io/apimachinery k8s.io/client-go
""".split()


def read(module: GoModule) -> set[Name]:
    import tree_sitter
    import tree_sitter_go

    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_go.language()))
    found: set[Name] = set()

    def text(node: Any) -> str:
        return node.text.decode("utf-8", "replace")

    def add(owner: str, name: str, field: str | None = None) -> None:
        if name[:1].isupper() and (field is None or field[:1].isupper()):
            found.add(Name(owner, name, field))

    def declared(node: Any, owner: str) -> None:
        if node.type == "function_declaration":
            add(owner, text(node.child_by_field_name("name")))
        elif node.type in ("const_spec", "var_spec"):
            for name in node.children_by_field_name("name"):
                add(owner, text(name))
        elif node.type in ("type_spec", "type_alias"):
            name = text(node.child_by_field_name("name"))
            add(owner, name)
            struct = node.child_by_field_name("type")
            if struct is not None and struct.type == "struct_type":
                for item in struct.named_children[0].named_children:
                    for field in item.children_by_field_name("name"):
                        add(owner, name, text(field))
        elif node.type.endswith(("_declaration", "_spec_list")):
            for child in node.named_children:
                declared(child, owner)

    for folder, files in module.folders.items():
        for _, data in files:
            tree = parser.parse(data or b"")
            if not tree.root_node.has_error:
                for node in tree.root_node.named_children:
                    if node.type != "method_declaration":
                        declared(node, f"{module.path}/{folder}".strip("/"))
    return found


def measure(name: str) -> tuple[str, Counter[str], list[str]]:
    registry = GoRegistry()
    module = registry.package(name, registry._newer(name)[-1])
    names = read(module)
    count: Counter[str] = Counter()
    wrong = []
    for symbol in names:
        state = module.state(symbol)
        count[state.value] += 1
        if state is not State.EXISTS:
            wrong.append(f"{symbol} is {state.value}")
    # The other way around: what only depfloor finds would hide a problem.
    known = {(n.owner, n.member) for n in names}
    for folder in module.folders:
        owner = f"{module.path}/{folder}".strip("/")
        package = module.package(owner)
        for member in package.names if package and package.reliable else ():
            if member[:1].isupper() and (owner, member) not in known:
                count["only here"] += 1
                wrong.append(f"{owner}.{member} was not found by tree-sitter")
    return name, count, wrong


def main() -> int:
    total: Counter[str] = Counter()
    failed = 0
    with ProcessPoolExecutor(max_workers=6) as pool:
        for name, count, wrong in pool.map(measure, sys.argv[1:] or MODULES):
            print(name, dict(sorted(count.items())))
            for line in wrong[:10]:
                print("    ", line)
            total += count
            failed += count["missing"]
    print("total", dict(sorted(total.items())))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
