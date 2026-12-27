"""Small, offline counterexamples to purely lexical ranking."""
import ast

import pytest

from testagent.impact import changed_symbols, impact_paths
from testagent.priority import _expectations, _functions, _runtime_phrases, prioritize


def catalog(source, changes):
    tree = ast.parse(source)
    return impact_paths(tree, dict(_functions(tree)), changes)


@pytest.mark.parametrize("path,symbol", [
    ("src/pkg/__init__.py", "pkg.parse"),
    ("src/pkg/api.py", "pkg.api.parse"),
    ("tools/helper.py", "tools.helper.parse"),
    ("main.py", "main.parse"),
])
def test_only_modified_functions_are_linked(path, symbol):
    a = ast.parse("def parse(): return 1\ndef same(): pass")
    b = ast.parse("def parse(): return 2\ndef same(): pass")
    assert changed_symbols(path, a, b) == {symbol}


@pytest.mark.parametrize("binding,call", [
    ("from pkg.api import parse as read", "read"),
    ("import pkg.api as api", "api.parse"),
    ("from pkg import api", "api.parse"),
    ("import pkg.api", "pkg.api.parse"),
])
def test_aliases_through_shared_wrappers(binding, call):
    source = f"""{binding}
def inner(): return {call}()
def outer(): return inner()
class TestThing:
    def test_it(self): return outer()
"""
    links = catalog(source, {"pkg.api.parse"})
    assert links["TestThing::test_it"] == ["outer", "inner", "pkg.api.parse"]
    assert not catalog(source, {"other.api.parse"})


def test_cycles_and_shortest_path():
    source = """
from pkg import parse
def slow(): return fast()
def fast(): return slow() or parse()
def test_it(): return slow() or fast()
def loop(): return loop()
"""
    links = catalog(source, {"pkg.parse"})
    assert links["test_it"] == ["fast", "pkg.parse"]
    assert "loop" not in links


def test_fixture_and_local_assignment_shadow_import():
    source = """
from pkg import parse
def test_arg(parse): return parse()
def test_assign():
    parse = lambda: 0
    return parse()
"""
    assert not catalog(source, {"pkg.parse"})


def test_no_false_loss_for_message_moved_across_files(tmp_path):
    old, new = tmp_path / "base", tmp_path / "head"
    for root, name in [(old, "api.py"), (new, "message.py")]:
        root.mkdir()
        (root / name).write_text('MSG = "a very specific warning"')
        (root / "test_api.py").write_text('def test_old(): assert "a very specific warning" in msg')
    plan = prioritize(old, new, ["test_api.py::test_old"])
    assert plan["tests"][0]["signals"]["removed_phrases"] == 0


def test_ignore_docstrings_arguments_and_negative_checks():
    tree = ast.parse('''
"""old string in docs"""
def test_example():
    """old string in docs"""
    foo("old string in docs")
    assert "old string in docs" not in value
    asserted = "old string in docs"
    assert actual != asserted
''')
    assert _expectations(tree.body[1]) == (set(), 0)
    assert not _runtime_phrases(ast.parse('def f():\n    """only documentation here"""'))


def test_local_warning_regex_beats_a_long_unrelated_docstring(tmp_path):
    old, new = tmp_path / "a", tmp_path / "b"
    for root, message in [(old, "retry in 5.0 minutes"), (new, "retry later")]:
        root.mkdir()
        (root / "client.py").write_text(f'raise Exception("{message}")')
        (root / "test_client.py").write_text(r'''
def test_a():
    """retry in 5.0 minutes"""
    send()
def test_b():
    pattern: str = r"retry in 5\.0 minutes"
    with pytest.raises(Exception, match=pattern):
        send()
''')
    keys = ["test_client.py::test_a", "test_client.py::test_b"]
    chosen = prioritize(old, new, keys, 1)["tests"][0]
    assert chosen["id"] == keys[1]
    assert chosen["signals"]["removed_phrases"] > 0


def test_fanout_counts_functions_and_does_not_import_code(tmp_path):
    old, new = tmp_path / "a", tmp_path / "b"
    for root, value in [(old, 1), (new, 2)]:
        root.mkdir()
        (root / "service.py").write_text(f'def price(): return {value}')
        (root / "test_price.py").write_text('''
from service import price
raise AssertionError("must not be imported")
def helper(): return price()
def test_a(): return helper()
def test_b(): return helper()
''')
    keys = [f"test_price.py::test_{name}" for name in ("a[1]", "a[2]", "b")]
    plan = prioritize(old, new, keys)
    assert len(plan["tests"]) == 3
    for entry in plan["tests"]:
        assert entry["signals"]["helper_fanout"] == 2
        assert entry["signals"]["call_path"] == ["helper", "service.price"]
