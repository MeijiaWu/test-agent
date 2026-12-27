from testagent.sandbox import parse_any, parse_pytest


def test_only_outer_short_summary_counts():
    text = """captured output
======== short test summary info ========
FAILED inner.py::test_x - inner exception
======== short test summary info ========
FAILED test_outer.py::test_b - same ID as an outer test
PASSED inner.py::test_hidden
\x1b[31m======== short test summary info ========\x1b[0m
FAILED test_outer.py::test_a[1 - x] - outer failure
PASSED test_outer.py::test_b
1 failed, 1 passed
"""
    expected = {"test_outer.py::test_a[1 - x]": "FAILED", "test_outer.py::test_b": "PASSED"}
    assert parse_pytest(text) == parse_any(text) == expected


def test_empty_final_summary_does_not_resurrect_inner_verbose_lines():
    log = "test_nested.py::test_old PASSED\n=== short test summary info ===\n"
    assert parse_any(log) == {}


def test_outer_duplicates_remain_ambiguous():
    text = "=== short test summary info ===\nPASSED p.py::test_one\nFAILED p.py::test_one - bad"
    assert parse_pytest(text) == {"p.py::test_one": "DUPLICATE"}


def test_headerless_verbose_fallback():
    assert parse_any("p.py::test_x PASSED [100%]") == {"p.py::test_x": "PASSED"}
