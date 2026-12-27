"""Regression tests for evidence, independent of the candidate patch author."""
from unittest.mock import Mock

import pytest

from conftest import GOOD_FIX
from test_agent import make
from testagent.prune import func_name, match_id
from testagent.sandbox import parse_pytest, Sandbox
from testagent.schemas import ExecResult
from testagent.verification import compare_runs

A = "tests/test_api.py::TestA::test_x[one]"
B = "tests/test_api.py::TestA::test_x[two]"


def run(states, **kw):
    exit_code = kw.pop("exit_code", int("FAILED" in states.values()))
    return ExecResult(command="pytest", output="", statuses=states, exit_code=exit_code, **kw)


@pytest.mark.parametrize("changed", [
    run({A: "PASSED"}),
    run({A: "PASSED", B: "FAILED"}),
    run({A: "PASSED", B: "SKIPPED"}),
    run({A: "PASSED", B: "PASSED"}, consistent=False),
    run({A: "PASSED", B: "PASSED"}, timed_out=True),
    run({A: "PASSED", B: "PASSED"}, exit_code=2),
    run({A: "FAILED", B: "FAILED"}, exit_code=3),
])
def test_cannot_infer_success_from_partial_or_abnormal_execution(changed):
    before = run({A: "FAILED", B: "FAILED"})
    assert compare_runs(before, changed)[0] == "unverified"


def test_same_name_in_different_classes():
    other = A.replace("TestA", "TestB")
    before = run({A: "FAILED", other: "FAILED"})
    assert compare_runs(before, run({A: "PASSED", other: "FAILED"}))[0] == "unverified"
    assert compare_runs(before, run({A: "PASSED", other: "PASSED"}))[0] == "confirmed"


def test_interrupt_before_and_new_regression():
    before = {A: "FAILED", B: "PASSED"}
    passed = run({A: "PASSED", B: "PASSED"})
    assert compare_runs(run(before, exit_code=2), passed)[0] == "unverified"
    assert compare_runs(run(before), run({A: "PASSED", B: "FAILED"}))[0] == "unverified"


def test_reruns_compare_exit_codes():
    sandbox = Sandbox()
    sandbox._run_once = Mock(side_effect=[run({A: "FAILED"}), run({A: "FAILED"}, exit_code=2)])
    assert not sandbox.run_tests({}).consistent


def test_unique_full_ids_with_separators():
    key = A.replace("one", "one - two::three")
    assert parse_pytest(f"FAILED {key} - mismatch") == {key: "FAILED"}
    assert parse_pytest(f"PASSED {key}\nFAILED {key}") == {key: "DUPLICATE"}
    assert func_name(key) == "test_x"
    assert match_id(A, [B]) is None


def test_partial_fix_does_not_confirm_the_whole_page_range(toy_task):
    pages = """import pytest
from shop.paginate import paginate

@pytest.mark.parametrize('page', [1, 2])
def test_default_limit(page):
    assert paginate(list(range(100)), page=page) == list(range(10 * (page - 1), 10 * page))
"""
    agent, llm = make([pages])
    llm.script["candidate_fix"] = [GOOD_FIX.replace("limit = DEFAULT_LIMIT",
                                                    "limit = DEFAULT_LIMIT if page == 1 else 50")]
    result = agent.run(toy_task)
    assert result["fix"]["status"] == "ok"
    assert result["final_fix_check"] == "unverified"
    assert "candidate_fix" not in result["report"]
