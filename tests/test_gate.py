"""The regression-test gate on the toy repository: real pytest runs, no model for the check."""
import json
import shutil
from pathlib import Path

import pytest

from conftest import GOOD_TEST, TOY, script
from testagent import gate
from testagent.cli import main
from testagent.config import Config
from testagent.llm import ScriptedLLM
from testagent.sandbox import parse_pytest, summary_lines
from testagent.schemas import ExecResult

BASE = TOY / "repo"
FIX = (TOY / "fix.patch").read_text()
ISSUE = (TOY / "ISSUE.md").read_text()
A = "tests/test_api.py::TestA::test_x[one]"
B = "tests/test_api.py::TestA::test_x[two]"


def change(tmp_path, tests="", fix=("limit = 50", "limit = DEFAULT_LIMIT"), files=None) -> Path:
    """A checkout of the toy repository with a change: a source edit, appended tests, extra files."""
    head = tmp_path / "head"
    shutil.copytree(BASE, head, ignore=shutil.ignore_patterns("__pycache__"))
    source = head / "shop" / "paginate.py"
    assert fix[0] in source.read_text()
    source.write_text(source.read_text().replace(*fix))
    if tests:
        with (head / "tests" / "test_paginate.py").open("a") as stream:
            stream.write("\n\n" + tests)
    for path, content in (files or {}).items():
        (head / path).write_text(content)
    return head


def by_name(result) -> dict:
    return {row["id"].split("::", 1)[-1]: row for row in result["tests"]}


def run(states, output="", **kw):
    exit_code = kw.pop("exit_code", int(bool({"FAILED", "ERROR"} & set(states.values()))))
    return ExecResult(command="pytest", output=output, statuses=states, exit_code=exit_code, **kw)


# ------------------------------------------------------------- the four cells
def test_a_test_that_fails_before_and_passes_after_is_valid(tmp_path):
    head = change(tmp_path, "def test_default_limit_is_ten():\n    assert len(paginate(list(range(100)))) == 10\n")
    result = gate.check(BASE, head)
    rows = by_name(result)
    assert result["verdict"] == "valid"
    assert rows["test_default_limit_is_ten"] == dict(
        id="tests/test_paginate.py::test_default_limit_is_ten", before="FAILED", after="PASSED",
        changed=True, verdict="valid", reason="assert 50 == 10")
    # tests the change did not touch are run too, and are not blamed for carrying no signal
    assert rows["test_second_page"]["verdict"] == "no_signal" and not rows["test_second_page"]["changed"]
    assert result["changed"] == {"tests": ["tests/test_paginate.py"], "test_support": [],
                                 "source": ["shop/paginate.py"]}


def test_a_test_that_already_passes_on_the_old_code_proves_nothing(tmp_path):
    head = change(tmp_path, "def test_explicit_limit():\n    assert len(paginate(list(range(100)), limit=10)) == 10\n")
    result = gate.check(BASE, head)
    assert result["verdict"] == "no_valid_test"
    assert by_name(result)["test_explicit_limit"]["verdict"] == "no_signal"
    assert by_name(result)["test_explicit_limit"]["changed"]


def test_a_change_without_tests(tmp_path):
    result = gate.check(BASE, change(tmp_path))
    assert result["verdict"] == "no_tests" and result["tests"] == []


def test_parameters_are_judged_one_by_one(tmp_path):
    # a partial fix: page 1 recovers, page 2 does not. Merging the two IDs would call it valid.
    pages = ("import pytest\n\n\n@pytest.mark.parametrize('page', [1, 2])\ndef test_default_limit(page):\n"
             "    assert paginate(list(range(100)), page=page) == list(range(10 * (page - 1), 10 * page))\n")
    head = change(tmp_path, pages, fix=("limit = 50", "limit = DEFAULT_LIMIT if page == 1 else 50"))
    result = gate.check(BASE, head)
    rows = by_name(result)
    assert rows["test_default_limit[1]"]["verdict"] == "valid"
    assert rows["test_default_limit[2]"]["verdict"] == "still_failing"
    assert result["verdict"] == "still_failing"


def test_breaking_an_untouched_test_is_a_regression(tmp_path):
    head = change(tmp_path, "def test_default_limit_is_ten():\n    assert len(paginate(list(range(100)))) == 10\n")
    source = head / "shop" / "paginate.py"
    source.write_text(source.read_text().replace("return max(1, -(-n_items //", "return max(1, (n_items //"))
    result = gate.check(BASE, head)
    rows = by_name(result)
    assert rows["test_page_count"]["verdict"] == "regression" and not rows["test_page_count"]["changed"]
    assert rows["test_default_limit_is_ten"]["verdict"] == "valid"
    assert result["verdict"] == "regression"


def test_a_failing_unittest_subtest_fails_its_test(tmp_path):
    # pytest 9 prints the test as PASSED and each failed subtest on a line of its own
    cases = ("import unittest\n\n\nclass DefaultLimit(unittest.TestCase):\n    def test_default_limit(self):\n"
             "        for size in (60, 100):\n            with self.subTest(size=size):\n"
             "                self.assertEqual(len(paginate(list(range(size)))), 10)\n")
    result = gate.check(BASE, change(tmp_path, cases))
    row = by_name(result)["DefaultLimit::test_default_limit"]
    assert (row["before"], row["after"], row["verdict"]) == ("FAILED", "PASSED", "valid")
    assert row["reason"] and result["verdict"] == "valid"      # the wording depends on the pytest version


def test_subtest_lines_of_the_summary():
    log = ("=========================== short test summary info ============================\n"
           "PASSED test_sub.py::T::test_mixed\n"
           "PASSED test_sub.py::T::test_other\n"
           "FAILED test_sub.py::T::test_plain - AssertionError: outer\n"
           "SUBFAILED(i=2, note='a (b) c') test_sub.py::T::test_mixed - AssertionError: 2 == 2\n"
           "SUBFAILED(k='x') test_sub.py::T::test_plain\n"
           "========================= 3 failed, 3 passed in 0.03s ==========================\n")
    assert parse_pytest(log) == {"test_sub.py::T::test_mixed": "FAILED", "test_sub.py::T::test_other": "PASSED",
                                 "test_sub.py::T::test_plain": "FAILED"}
    assert ("SUBFAILED", "test_sub.py::T::test_mixed", "subtest (i=2, note='a (b) c'): AssertionError: 2 == 2") \
        in list(summary_lines(log))


# ------------------------------------------------ failing is not always evidence
def test_a_file_that_cannot_be_collected_on_the_old_code_is_not_evidence(tmp_path):
    # the module imports a name that only the change adds: it "fails" before for the wrong reason
    head = change(tmp_path, fix=("MAX_LIMIT = 100", "MAX_LIMIT = 100\nFIRST_PAGE = 1"), files={
        "tests/test_first_page.py": "from shop.paginate import FIRST_PAGE\n\n\ndef test_first():\n    assert FIRST_PAGE == 1\n"})
    result = gate.check(BASE, head)
    assert result["verdict"] == "unverified"
    [row] = result["tests"]
    assert row["id"] == "tests/test_first_page.py" and row["verdict"] == "unverified"
    assert row["note"].startswith("on the old code: not collected") and "FIRST_PAGE" in row["note"]


def test_a_missing_name_inside_the_test_is_weak_evidence(tmp_path):
    head = change(tmp_path, fix=("MAX_LIMIT = 100", "MAX_LIMIT = 100\nFIRST_PAGE = 1"), files={
        "tests/test_first_page.py": "import shop.paginate\n\n\ndef test_first():\n    assert shop.paginate.FIRST_PAGE == 1\n"})
    result = gate.check(BASE, head)
    [row] = result["tests"]
    assert (row["before"], row["after"], row["verdict"], row["weak"]) == ("FAILED", "PASSED", "valid", True)
    assert row["reason"].startswith("AttributeError")
    assert result["verdict"] == "weak"


def test_conftest_and_other_test_side_files_travel_to_the_old_code(tmp_path):
    # without the new fixture the test would end in a setup error on the old code
    head = change(tmp_path, files={
        "tests/conftest.py": "import pytest\n\n\n@pytest.fixture\ndef hundred():\n    return list(range(100))\n",
        "tests/test_default.py": "from shop.paginate import paginate\n\n\ndef test_default(hundred):\n    assert len(paginate(hundred)) == 10\n"})
    result = gate.check(BASE, head)
    [row] = result["tests"]
    assert (row["before"], row["verdict"], row.get("weak")) == ("FAILED", "valid", None)
    assert result["changed"]["test_support"] == ["tests/conftest.py"] and result["verdict"] == "valid"


def test_each_side_imports_its_own_code_under_a_src_layout(tmp_path):
    for name, value in (("base", 1), ("head", 2)):
        package = tmp_path / name / "src" / "pkg"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text(f"def answer():\n    return {value}\n")
    tests = tmp_path / "head" / "tests"
    tests.mkdir()
    (tests / "test_answer.py").write_text("from pkg import answer\n\n\ndef test_answer():\n    assert answer() == 2\n")
    result = gate.check(tmp_path / "base", tmp_path / "head")
    assert result["verdict"] == "valid" and result["tests"][0]["reason"] == "assert 1 == 2"


# -------------------------------------------------------- unusable evidence
@pytest.mark.parametrize("before, after, note", [
    (run({A: "FAILED"}, timed_out=True), run({A: "PASSED"}), "on the old code: timed out"),
    (run({A: "FAILED"}, consistent=False), run({A: "PASSED"}), "on the old code: the outcome changed"),
    (run({A: "FAILED"}), run({A: "PASSED"}, consistent=False), "on the new code: the outcome changed"),
    (run({A: "FAILED"}), run({}, exit_code=5), "on the new code: not collected"),
])
def test_an_unusable_run_gives_no_verdict_for_the_file(before, after, note):
    [row] = gate.judge("tests/test_api.py", before, after)
    assert row["verdict"] == "unverified" and row["note"].startswith(note)
    assert gate.headline([row], True) == "unverified"


def test_an_exit_code_that_contradicts_the_results_gives_no_verdict():
    # every parsed test passed, yet pytest reported a failure: the run was not understood
    [row] = gate.judge("tests/test_api.py", run({A: "PASSED"}, exit_code=1), run({A: "PASSED"}))
    assert row["verdict"] == "unverified"
    assert row["note"] == "on the old code: exit code 1 disagrees with the per-test results"
    [row] = gate.judge("tests/test_api.py", run({A: "FAILED"}), run({A: "FAILED"}, exit_code=0))
    assert row["note"].startswith("on the new code: exit code 0 disagrees")


def test_skipped_and_one_sided_ids_are_not_judged():
    rows = gate.judge("tests/test_api.py", run({A: "FAILED", B: "SKIPPED"}), run({A: "PASSED", B: "PASSED"}),
                      {"TestA::test_x"})
    assert [r["verdict"] for r in rows] == ["valid", "unverified"]
    rows = gate.judge("tests/test_api.py", run({A: "FAILED"}), run({A: "PASSED", B: "PASSED"}), {"TestA::test_x"})
    assert rows[1]["note"] == "did not run on both sides"
    # the valid parameter stands, the other one is reported as it is
    assert gate.headline(rows, True) == "valid"


def test_a_failure_that_was_there_before_does_not_block_an_untouched_test():
    old = "tests/test_api.py::test_known_failure"
    rows = gate.judge("tests/test_api.py", run({A: "FAILED", old: "FAILED"}), run({A: "PASSED", old: "FAILED"}),
                      {"TestA::test_x"})
    assert {r["id"]: r["verdict"] for r in rows} == {A: "valid", old: "still_failing"}
    assert gate.headline(rows, True) == "valid"


def test_an_attribute_error_raised_by_the_bug_itself_is_evidence():
    # found on click d251cb0: the bug was an AttributeError for an attribute that already existed
    summary = ("=========== short test summary info ===========\n"
               "FAILED {} - AttributeError: 'T' object has no attribute 'name'\n").format(A)
    [row] = gate.judge("tests/test_api.py", run({A: "FAILED"}, output=summary), run({A: "PASSED"}))
    assert row["verdict"] == "valid" and "weak" not in row
    [row] = gate.judge("tests/test_api.py", run({A: "FAILED"}, output=summary), run({A: "PASSED"}), added=["name"])
    assert row["weak"] and row["note"].endswith("a name the change adds: name")


def test_a_setup_error_before_the_change_is_weak():
    summary = "=========== short test summary info ===========\nERROR {} - fixture 'db' not found\n".format(A)
    [row] = gate.judge("tests/test_api.py", run({A: "ERROR"}, output=summary), run({A: "PASSED"}))
    assert row["verdict"] == "valid" and row["weak"] and row["reason"] == "fixture 'db' not found"


# ------------------------------------------------- nothing to demonstrate
def test_a_change_without_executable_code_needs_no_regression_test(tmp_path):
    source = (BASE / "shop" / "paginate.py").read_text()
    reworded = "# reworded comment\n" + source.replace("starts at 1", "starts at one")
    assert "starts at one" in reworded
    head = change(tmp_path, "def test_extra():\n    assert paginate([1]) == [1]\n", fix=("limit = 50", "limit = 50"),
                  files={"shop/paginate.py": reworded, "README.md": "docs\n", "shop/paginate.pyi": "x: int\n"})
    result = gate.check(BASE, head)
    assert result["verdict"] == "no_code_change" and result["tests"] == []
    assert "不适用" in gate.render(result) and "no_code_change" not in gate.BLOCKING


def test_a_docstring_edit_next_to_a_code_edit_is_still_a_code_change(tmp_path):
    source = (BASE / "shop" / "paginate.py").read_text().replace("starts at 1", "starts at one")
    head = change(tmp_path, files={"shop/paginate.py": source.replace("limit = 50", "limit = DEFAULT_LIMIT")})
    assert gate.check(BASE, head)["verdict"] == "no_tests"


# --------------------------------------------------------- filling the gap
def filled(tmp_path, writes):
    llm = ScriptedLLM(script=script(writes))
    cfg = Config()
    cfg.sandbox.timeout = 120
    return gate.fill(BASE, change(tmp_path), ISSUE, cfg, llm=llm), llm


def test_a_missing_test_is_written_and_must_pass_the_same_gate(tmp_path):
    made, llm = filled(tmp_path, [GOOD_TEST])
    assert made["status"] == "added" and made["oracle"] == "change under review"
    assert list(made["files"]) == ["tests/test_default_limit.py"]
    assert made["patch"].startswith("diff --git a/tests/test_default_limit.py")
    assert [(r["before"], r["after"], r["verdict"]) for r in made["tests"]] == [("FAILED", "PASSED", "valid")]
    assert made["agent"]["final_fix_check"] == "confirmed"
    # the change under review is the oracle: the model is never asked to guess a fix, nor shown one
    assert "candidate_fix" not in [task for task, _ in llm.prompts]
    assert not any("limit = DEFAULT_LIMIT" in prompt for _, prompt in llm.prompts)


def test_the_real_fix_refutes_an_expectation_the_fix_does_not_deliver(tmp_path):
    # fails on the old code (50 != 20) and the model calls it a reproduction, but the real fix gives 10
    wrong = GOOD_TEST.replace("== 10", "== 20")
    made, llm = filled(tmp_path, [wrong, GOOD_TEST])
    assert [task for task, _ in llm.prompts].count("write_tests") == 2
    redesign = [prompt for task, prompt in llm.prompts if task == "design_cases"][1]
    assert "The actual fix under review" in redesign and "assert 10 == 20" in redesign
    assert made["status"] == "added" and "== 10" in made["files"]["tests/test_default_limit.py"]


def test_a_generated_test_that_fails_the_gate_is_not_offered(tmp_path):
    wrong = GOOD_TEST.replace("== 10", "== 20")
    made, _ = filled(tmp_path, [wrong])
    assert made["status"] == "rejected" and made["patch"] == ""
    assert {r["verdict"] for r in made["tests"]} == {"still_failing"}


# ------------------------------------------------------------ command line
def test_command_line_reports_and_enforces(tmp_path, capsys):
    comment = tmp_path / "comment.md"
    main(["gate", "--base", str(BASE), "--patch", str(TOY / "prs" / "fix_with_test.patch"),
          "--markdown", str(comment), "--enforce"])
    assert json.loads(capsys.readouterr().out)["verdict"] == "valid"
    assert "✅ 有效" in comment.read_text() and "assert 50 == 10" in comment.read_text()

    with pytest.raises(SystemExit) as stop:
        main(["gate", "--base", str(BASE), "--patch", str(TOY / "prs" / "fix_with_blind_test.patch"),
              "--markdown", str(comment), "--lang", "en", "--enforce"])
    assert stop.value.code == 1
    assert json.loads(capsys.readouterr().out)["verdict"] == "no_valid_test"
    assert "No valid regression test" in comment.read_text()

    main(["gate", "--base", str(BASE), "--patch", str(TOY / "fix.patch")])      # reported, not enforced
    assert json.loads(capsys.readouterr().out)["verdict"] == "no_tests"


def test_a_patch_cannot_write_outside_the_copy(tmp_path):
    outside = ("diff --git a/../escaped.py b/../escaped.py\nnew file mode 100644\n--- /dev/null\n"
               "+++ b/../escaped.py\n@@ -0,0 +1 @@\n+x = 1\n")
    with pytest.raises(ValueError, match="does not apply"):
        gate.patched_copy(BASE, outside, tmp_path / "work" / "head")
    assert not (tmp_path / "work" / "escaped.py").exists()


def test_comment_keeps_ids_and_messages_inert():
    result = {"verdict": "valid", "tests": [
        dict(id="t.py::test_x[a|b `c`]", before="FAILED", after="PASSED", changed=True, verdict="valid",
             reason="assert 1 == 2\n@everyone ![x](http://e/x.png)"),
        dict(id="t.py::test_old", before="PASSED", after="PASSED", changed=False, verdict="no_signal")]}
    text = gate.render(result, "en")
    assert "| `t.py::test_x[a\\|b 'c']` | FAILED | PASSED | ✅ valid |" in text
    assert "`assert 1 == 2 @everyone ![x](http://e/x.png)`" in text       # one inline code span
    assert "1 more untouched tests pass on both sides." in text
