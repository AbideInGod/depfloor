import pytest
from conftest import symbols

OLD = """class Client:
    def __init__(self, a=1): self.a = a
    def get(self): ...
    def __enter__(self): return self
    async def __aenter__(self): return self
"""
NEW = OLD.replace("self.a = a", "self.a = a; self.b = a") + "    def put(self, x=1): ...\n"


def lib(old: str, new: str) -> dict:
    return {"lib": {v: {"lib/__init__.py": s} for v, s in (("1.0", old), ("3.0", new))}}


@pytest.mark.parametrize(
    "code",
    [
        "import lib\nc = lib.Client(a=1)\nc.put()",
        "from lib import Client\ndef f():\n    c = Client()\n    c.put()",
        "from lib import Client\nc = Client()\ndef f():\n    c.put()",
        "import lib\nlib.Client().put()",
        "import lib\nwith lib.Client() as c:\n    c.put()",
        "import lib\nasync def f():\n    async with lib.Client() as c:\n        c.put()",
        "import lib\ndef f(c: lib.Client): c.put()",
        "import lib\ndef f(c: 'lib.Client | None' = None): c.put()",
        "from typing import Optional\nimport lib\ndef f(c: Optional[lib.Client]): c.put()",
        "import lib\nc: lib.Client = make()\nc.put()",
        "import lib\nc = None\nc = lib.Client()\nc.put()",
        "import lib\nclass A:\n    def __init__(self): self.c = lib.Client()\n"
        "    def f(self): self.c.put()",
        "import lib\nclass A:\n    def __init__(self, c: lib.Client):\n        self.c = c\n"
        "    def f(self):\n        def g(): self.c.put()",
        "import lib\nclass A:\n    c = lib.Client()\n    def f(self): self.c.put()",
        "import lib\nclass A:\n    def f(self):\n        self.c: lib.Client = x()\n"
        "        self.c.put()",
    ],
)
def test_methods_of_objects(run, code):
    assert symbols(run(code, lib(OLD, NEW))) == ["lib.Client().put"]


def test_attributes_and_arguments_of_objects(run):
    new = NEW.replace("def get(self)", "def get(self, timeout=1)")
    code = "import lib\nc = lib.Client()\nc.get(timeout=1)\nc.b\nc.a"
    assert symbols(run(code, lib(OLD, new))) == ["lib.Client().b", "lib.Client().get(timeout=)"]


@pytest.mark.parametrize(
    "code",
    [
        "import lib\nc = lib.Client()\nc = wrap(c)\nc.put()",
        "import lib\nc = lib.Client()\nfor c in x: c.put()",
        "import lib\nc = lib.Client()\nc.put = 1\nc.put()",
        "import lib\nc = lib.Client()\nif hasattr(c, 'put'): c.put()",
        "import lib\ndef f(c: lib.Client):\n    if isinstance(c, Mine): c.put()",
        "import lib\ndef f(*c: lib.Client): c.put()",
        "import lib\ndef f(c: list[lib.Client]): c.put()",
        "import lib\nclass A:\n    def __init__(self): self.c = lib.Client()\n"
        "    def g(self): self.c = other()\n    def f(self): self.c.put()",
        "import lib\nclass A:\n    def __init__(self): self.c = lib.Client()\n"
        "    @staticmethod\n    def f(self): self.c.put()",
        "import lib\nclass A:\n    def __init__(self): self.c = lib.Client()\n"
        "class B:\n    def f(self): self.c.put()",
        "import lib\nc: lib.Client = Mine()\nc.put()",
        "import lib\nc = lib.Client()\nif type(c) is Mine: c.put()",
        "import lib\ndef f():\n    c = lib.Client()\n    def g():\n        nonlocal c\n"
        "        c = Other()\n    g()\n    c.put()",
        "import lib\nclass A:\n    def __init__(self): self.c = lib.Client()\n"
        "    def f(self): self.c.put()\ndef g(a): a.c = Other()",
        "import lib\nc = c()\nc.put()",
        "import lib\nlib = lib.Client()\nlib.put()",
    ],
)
def test_other_objects_are_not_confused(run, code):
    assert symbols(run(code, lib(OLD, NEW))) == []


@pytest.mark.parametrize(
    "old",
    [
        OLD + "    def __getattr__(self, name): return 1",
        OLD + "    def __getattribute__(self, name): return 1",
        OLD + "    def load(self, d): self.__dict__.update(d)",
        OLD + "    def load(self, d):\n        for k in d: setattr(self, k, 1)",
        OLD + "    def __new__(cls): return Other()",
        OLD + "    def load(self): self.put = 1",
        OLD + "def extend(c): c.put = 1",
        OLD + "def extend(c): setattr(c, 'put', 1)",
        OLD.replace("Client:", "Client(Unknown):"),
        OLD.replace("Client:", "Client(metaclass=M):"),
        "def Client(): ...",
        "Client = make()",
    ],
)
def test_attributes_that_objects_may_have_are_uncertain(run, old):
    assert symbols(run("import lib\nc = lib.Client()\nc.put()", lib(old, NEW))) == []


def test_what_with_gives_may_be_something_else(run):
    old = OLD.replace("return self", "return Other()")
    code = "import lib\nwith lib.Client() as c: c.put()"
    assert symbols(run(code, lib(old, NEW))) == []


def test_calls_inside_a_chain_are_still_checked(run):
    new = NEW.replace("a=1", "a=1, z=1")
    code = "import lib\nlib.Client(z=1).get()"
    assert symbols(run(code, lib(OLD, new))) == ["lib.Client(z=)"]


SETS = "def fill(o, d):\n    for k in d: setattr(o, k, d[k])\n"


@pytest.mark.parametrize(
    "old",
    [
        f"from .u import fill\n{OLD}    def more(self, **d): fill(self, d)\n",
        f"def _setup(self): self.b = 1\n{OLD}    def more(self): _setup(self)\n",
        f"import ext\n{OLD}    def more(self): ext.fill([self])\n",
        "def _init(self): self.b = 1\nclass Client:\n    __init__ = _init\n",
        "class Client: pass\ndef f(g): setattr(g(1), 'b', 1)\n",
        "class Client:\n    @wrapped\n    def __init__(self): pass\n",
    ],
)
def test_other_code_may_set_attributes(run, old):
    packages = lib(old, NEW)
    packages["lib"]["1.0"]["lib/u.py"] = SETS
    assert symbols(run("import lib\nlib.Client().b", packages)) == []
