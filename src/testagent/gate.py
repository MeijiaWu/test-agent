"""Regression-test gate for a bug-fix change. The check itself uses no model.

A bug fix should come with a test that fails before the fix and passes after
it. The tests of the proposed revision are run twice -- on the old code and on
the new code -- and every test ID lands in one cell:

    old code   new code   verdict
    failed     passed     valid          the test demonstrates the fix
    passed     passed     no_signal      the test does not notice the change
    failed     failed     still_failing  wrong test, or the bug is not fixed
    passed     failed     regression     the change broke this test

"Old code" is the base checkout plus the test-side files of the proposed
revision (tests, conftest, test data): the question is what the new tests say
about the old implementation. Everything else is ``unverified``: a timeout, an
outcome that changes between runs, a skipped test, a file that cannot even be
collected on the old code because it imports a name the change adds, an exit
code that disagrees with the per-test results. An unverified result never
counts as evidence. A change that edits no executable code (documentation,
comments, docstrings, type stubs) is ``no_code_change`` and runs nothing.

Only when no test is valid may one be generated (``fill``). The existing agent
writes it from the issue text; the change under review replaces the
self-written candidate fix as the oracle. A generated test is reported only if
it passes this same gate.

Both runs execute the project's tests. Use a disposable runner without secrets.
"""

from __future__ import annotations

import ast
import filecmp
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

from .patch import new_files_patch
from .rag import is_test_path
from .sandbox import SUBFAILED, LocalSandbox, summary_lines
from .schemas import ExecResult
from .triage import COLLECTION

_SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".tox", ".nox",
              ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache"}
_FUNC = (ast.FunctionDef, ast.AsyncFunctionDef)
_RAN = {"PASSED", "FAILED", "ERROR"}
_BAD = {"FAILED", "ERROR"}
# The old code lacks a name the test uses. If the change adds that name, the test fails on the
# old code without showing the bug. An AttributeError raised by the bug itself is evidence.
_MISSING = re.compile(r"has no attribute '(\w+)'|name '(\w+)' is not defined|cannot import name '(\w+)'"
                      r"|No module named '[\w.]*?(\w+)'|unexpected keyword argument '(\w+)'")
_PROSE = (".md", ".rst", ".txt", ".pyi")
# Verdicts for the whole change, and which of them fail ``--enforce``.
BLOCKING = {"no_tests", "no_valid_test", "still_failing", "regression"}


# ------------------------------------------------------------ what changed
def _files(root: Path) -> set[str]:
    found = set()
    for parent, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.endswith(".egg-info")]
        for name in names:
            path = Path(parent, name)
            if not name.endswith(".pyc") and not path.is_symlink():
                found.add(path.relative_to(root).as_posix())
    return found


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _tests(text: str) -> dict[str, str] | None:
    """Qualified test name as pytest spells it (``Class::test_x``) -> AST dump.
    ``None`` if the file does not parse."""
    def walk(body, prefix):
        for node in body:
            if isinstance(node, _FUNC) and node.name.startswith("test"):
                yield prefix + node.name, ast.dump(node)
            elif isinstance(node, ast.ClassDef):
                yield from walk(node.body, prefix + node.name + "::")
    try:
        return dict(walk(ast.parse(text).body, ""))
    except SyntaxError:
        return None


def _code(text: str) -> str | None:
    """The module without docstrings (comments and layout are not in the AST)."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, *_FUNC)) and node.body:
            first = node.body[0]
            value = first.value if isinstance(first, ast.Expr) else None
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                node.body = node.body[1:] or [ast.Pass()]
    return ast.dump(tree)


def _prose(path: str) -> bool:
    """Documentation, type stubs and tooling configuration (``.github``, dotfiles): nothing a
    test could observe at run time."""
    top = path.split("/")[0]
    return path.endswith(_PROSE) or top in ("docs", "doc") or top.startswith(".")


def _names(text: str) -> set[str]:
    """Identifiers a module defines or mentions."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set()
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, (ast.ClassDef, *_FUNC)):
            found.add(node.name)
        elif isinstance(node, (ast.arg, ast.keyword)) and node.arg:
            found.add(node.arg)
        elif isinstance(node, ast.alias):
            found.add((node.asname or node.name).split(".")[-1])
    return found


def _same_code(base: Path, head: Path, path: str) -> bool:
    if _prose(path):
        return True
    if not path.endswith(".py") or not (base / path).is_file() or not (head / path).is_file():
        return False
    old, new = _code(_read(base / path)), _code(_read(head / path))
    return old is not None and old == new


def plan(base: Path, head: Path) -> dict:
    """Split a change into test files to run, other test-side files and source files."""
    old, new = _files(base), _files(head)
    changed = sorted(p for p in new if p not in old or not filecmp.cmp(base / p, head / p, shallow=False))
    deleted = sorted(old - new)
    run, edited, support, source = [], {}, [], []
    for path in changed:
        if not is_test_path(path):
            source.append(path)
            continue
        tests = _tests(_read(head / path)) if path.endswith(".py") else {}
        if tests == {}:                         # conftest, helpers, data: needed, not run on their own
            support.append(path)
            continue
        before = (_tests(_read(base / path)) or {}) if path in old else {}
        run.append(path)                        # a file that does not parse is left to pytest to report
        edited[path] = sorted(name for name, dump in (tests or {}).items() if before.get(name) != dump)
    removed_source = [p for p in deleted if not is_test_path(p)]
    added = set()                               # names that exist only after the change
    for path in source:
        if path.endswith(".py"):
            added |= _names(_read(head / path)) - (_names(_read(base / path)) if path in old else set())
            if path not in old:
                added.add(Path(path).stem)
    return {"run": run, "edited": edited, "support": support, "added_names": sorted(added),
            "removed_support": [p for p in deleted if is_test_path(p)],
            "source": source, "removed_source": removed_source,
            # False: only documentation, comments, docstrings or type stubs changed outside the tests
            "code": not all(_same_code(base, head, p) for p in source + removed_source)}


def patched_copy(base, patch: str, dest: Path) -> Path:
    """A copy of ``base`` with a unified diff applied. Git refuses paths outside the copy."""
    base = Path(base).resolve()
    if not base.is_dir():
        raise ValueError("provide a checkout directory")
    shutil.copytree(base, dest, symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    # Without a ceiling, a copy made inside some other work tree would be patched as part of it.
    done = subprocess.run(["git", "apply", "--whitespace=nowarn", "-"], cwd=dest, input=patch,
                          capture_output=True, text=True,
                          env={**os.environ, "GIT_CEILING_DIRECTORIES": str(dest.parent)})
    if done.returncode:
        raise ValueError(f"the patch does not apply: {done.stderr.strip()[:500]}")
    return dest


def _old_tree(base: Path, head: Path, change: dict, dest: Path) -> Path:
    """The old code with the test-side files of the proposed revision."""
    shutil.copytree(base, dest, symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    for path in change["run"] + change["support"]:
        (dest / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(head / path, dest / path)
    for path in change["removed_support"]:
        (dest / path).unlink(missing_ok=True)
    return dest


def _roots(tree: Path, pythonpath) -> tuple[str, ...]:
    return tuple(pythonpath) or ((".", "src") if (tree / "src").is_dir() else (".",))


def _runner(python, timeout, reruns, pythonpath):
    def run(tree: Path, path: str, content: str) -> ExecResult:
        # a wide report keeps the failure messages of the summary whole
        return LocalSandbox(tree, python=python, timeout=timeout, reruns=reruns,
                            pythonpath=_roots(tree, pythonpath), columns=240).run_tests({path: content})
    return run


# ---------------------------------------------------------------- verdicts
def _name(test_id: str) -> str:
    return test_id.partition("::")[2].partition("[")[0]


def _trouble(run: ExecResult) -> str | None:
    """Why one run of one test file says nothing about its tests, if so."""
    if run.timed_out:
        return "timed out"
    if not run.consistent:
        return "the outcome changed between runs (flaky)"
    if any("::" in key for key in run.statuses):
        # A run this parser does not fully understand must not be read as "all passed".
        if bool(run.exit_code) != any(status in _BAD for status in run.statuses.values()):
            return f"exit code {run.exit_code} disagrees with the per-test results"
        return None
    # pytest names a module that failed to import without a message: take it from the traceback
    said = [msg for status, _, msg in summary_lines(run.output) if status == "ERROR" and msg]
    said += re.findall(r"^E +(\S.*)$", run.output, re.M)[-1:]
    found = COLLECTION.search(run.output)
    return "not collected: " + (said[0] if said else found.group(0) if found
                                else f"exit code {run.exit_code} and no per-test result")


def judge(path: str, before: ExecResult, after: ExecResult, edited=(), added=()) -> list[dict]:
    """One row per test ID of one test file. A single file-level row if a run is unusable.

    ``edited`` holds the qualified names of the tests the change added or edited, ``added``
    the identifiers that exist in the source only after the change.
    Decisions use complete runner IDs: parameters are never merged.
    """
    for side, run in (("new", after), ("old", before)):
        why = _trouble(run)
        if why:
            return [dict(id=path, before=None, after=None, verdict="unverified", changed=True,
                         note=f"on the {side} code: {why}"[:300])]
    said = [{}, {}]                                # test id -> first failure message, per side
    for messages, run in zip(said, (before, after)):
        for status, key, msg in summary_lines(run.output):
            if status in _BAD or status == SUBFAILED:
                messages.setdefault(key, msg)
    rows = []
    for key in sorted(before.statuses.keys() | after.statuses.keys()):
        old, new = before.statuses.get(key), after.statuses.get(key)
        row = dict(id=key, before=old, after=new, changed=_name(key) in edited)
        if old not in _RAN or new not in _RAN:
            row.update(verdict="unverified", note="did not run on both sides" if None in (old, new)
                       else "skipped, expected failure or ambiguous id")
        elif new in _BAD:
            row.update(verdict="still_failing" if old in _BAD else "regression", reason=said[1].get(key, "")[:300])
        elif old in _BAD:
            reason = said[0].get(key, "")
            row.update(verdict="valid", reason=reason[:300])
            missing = next((name for found in _MISSING.finditer(reason) for name in found.groups()
                            if name in added), None)
            if missing:
                row.update(weak=True, note=f"fails on the old code only because it uses a name the "
                                           f"change adds: {missing}")
            elif old == "ERROR":
                row.update(weak=True, note="ends in a setup error on the old code, not in a failed assertion")
        else:
            row["verdict"] = "no_signal"
        rows.append(row)
    return rows


def headline(rows: list[dict], ran: bool) -> str:
    """One verdict for the change. Tests the change did not touch only count when they
    carry evidence (valid) or were broken by it (regression)."""
    if not ran:
        return "no_tests"
    if any(r["verdict"] == "regression" for r in rows):
        return "regression"
    if any(r["verdict"] == "still_failing" and r["changed"] for r in rows):
        return "still_failing"
    valid = [r for r in rows if r["verdict"] == "valid"]
    if any(not r.get("weak") for r in valid):
        return "valid"
    if valid:
        return "weak"
    if any(r["verdict"] == "unverified" and r["changed"] for r in rows):
        return "unverified"
    return "no_valid_test"


def _dirs(base, head) -> tuple[Path, Path]:
    base, head = Path(base).resolve(), Path(head).resolve()
    if not base.is_dir() or not head.is_dir():
        raise ValueError("provide two checkout directories")
    return base, head


def check(base, head, *, python: str = sys.executable, timeout: int = 600, reruns: int = 1,
          pythonpath=()) -> dict:
    """Run the changed test files of ``head`` on the old and on the new code."""
    base, head = _dirs(base, head)
    change = plan(base, head)
    rows = []
    if change["run"] and change["code"]:
        run = _runner(python, timeout, reruns, pythonpath)
        with tempfile.TemporaryDirectory(prefix="testagent_gate_") as tmp:
            old = _old_tree(base, head, change, Path(tmp) / "old")
            for path in change["run"]:
                content = _read(head / path)
                rows += judge(path, run(old, path, content), run(head, path, content), change["edited"][path],
                              change["added_names"])
    return {"verdict": headline(rows, bool(change["run"])) if change["code"] else "no_code_change", "tests": rows,
            "changed": {"tests": change["run"],
                        "test_support": change["support"] + change["removed_support"],
                        "source": change["source"] + change["removed_source"]}}


# ---------------------------------------------------- fill the gap with a model
def fill(base, head, issue: str, cfg, *, llm=None, tracer=None, python: str = sys.executable,
         pythonpath=()) -> dict:
    """Let the agent write a regression test from the issue, with the change under review as
    the oracle. The result is ``added`` only if every generated test passes the gate."""
    from .agent import TestAgent
    from .llm import OpenAICompatLLM
    from .rag import RepoIndex
    from .tracing import Tracer

    base, head = _dirs(base, head)
    change = plan(base, head)
    # Inside the agent's loop a run can only overlay Python files, so that check sees the Python
    # part of the change. The final gate below runs on the two real checkouts and decides.
    known = {p: _read(head / p) for p in change["source"] if p.endswith(".py")}
    exact = bool(known) and not any(p.endswith(".py") for p in change["removed_source"])
    run = _runner(python, cfg.sandbox.timeout, cfg.sandbox.reruns, pythonpath)
    with tempfile.TemporaryDirectory(prefix="testagent_gate_") as tmp:
        old = _old_tree(base, head, change, Path(tmp) / "old")
        sandbox = LocalSandbox(old, python=python, timeout=cfg.sandbox.timeout, reruns=cfg.sandbox.reruns,
                               pythonpath=_roots(old, pythonpath))
        agent = TestAgent(llm or OpenAICompatLLM(cfg.llm), sandbox,
                          RepoIndex.build(old, embed_model=cfg.agent.embed_model),
                          replace(cfg.agent, use_fix_check=exact), tracer or Tracer(), repo_root=old,
                          known_fix=known if exact else None)
        state = agent.run({"instance_id": "change-under-review", "repo": head.name,
                           "problem_statement": issue})
        files = state.get("final_files") or {}
        rows = []
        for path, content in files.items():
            rows += judge(path, run(old, path, content), run(head, path, content), _tests(content) or {},
                          change["added_names"])
    added = bool(rows) and all(r["verdict"] == "valid" and not r.get("weak") for r in rows)
    return {"status": "added" if added else "rejected" if files else "none",
            "files": files, "patch": new_files_patch(files) if added else "", "tests": rows,
            "oracle": "change under review" if exact else "final gate only",
            "agent": {key: state.get(key) for key in ("final_verdict", "final_fix_check", "stop_reason", "usage")}}


# ------------------------------------------------------------------ report
_TEXT = {
    "zh": {
        "title": "TestAgent · 回归测试检查",
        "head": ("测试", "修复前", "修复后", "结论"),
        "valid": "✅ 有效：至少一条测试在修复前失败、修复后通过。",
        "weak": "⚠️ 证据偏弱：修复前的失败只是因为测试用到了这次才新增的名字，或者是夹具报错，请人工确认。",
        "no_valid_test": "⚠️ 没有有效的回归测试：改动的测试在修复前就能通过，没测到这次修改。",
        "no_tests": "⚠️ 没有回归测试：这次改动没有新增或修改测试。",
        "no_code_change": "➖ 不适用：改动只涉及文档、注释、文档字符串或类型标注，没有可执行代码的变化。",
        "regression": "❌ 改动弄坏了测试：有测试在修复前通过、修复后失败。",
        "still_failing": "❌ 新测试在修复后仍然失败：测试写错了，或者问题没修好。",
        "unverified": "❔ 无法判定：运行不完整、不稳定，或测试在旧代码上无法收集。",
        "row": {"valid": "✅ 有效", "weak": "⚠️ 有效（弱）", "no_signal": "⚠️ 没测到这次修改",
                "still_failing": "❌ 仍然失败", "regression": "❌ 被改坏", "unverified": "❔ 无法判定",
                "old_failure": "原本就失败"},
        "why": "失败信息与说明",
        "rest": "另有 {n} 条未改动的测试前后都通过。",
        "added": "➕ 已补充回归测试（修复前失败、修复后通过，已过同一道检查）",
        "rejected": "未能补出通过检查的测试：{why}",
    },
    "en": {
        "title": "TestAgent · regression test check",
        "head": ("Test", "Before", "After", "Verdict"),
        "valid": "✅ Valid: at least one test fails before the change and passes after it.",
        "weak": "⚠️ Weak evidence: the test fails before the change only because it uses a name the "
                "change adds, or in setup. Please confirm by hand.",
        "no_valid_test": "⚠️ No valid regression test: the changed tests already pass before the change.",
        "no_tests": "⚠️ No regression test: the change adds or edits no test.",
        "no_code_change": "➖ Not applicable: only documentation, comments, docstrings or type stubs changed.",
        "regression": "❌ The change broke a test: it passed before and fails after.",
        "still_failing": "❌ A new test still fails after the change: wrong test, or the bug is not fixed.",
        "unverified": "❔ Undetermined: an incomplete or unstable run, or tests that cannot be collected "
                      "on the old code.",
        "row": {"valid": "✅ valid", "weak": "⚠️ valid (weak)", "no_signal": "⚠️ no signal",
                "still_failing": "❌ still failing", "regression": "❌ broken", "unverified": "❔ undetermined",
                "old_failure": "failed before too"},
        "why": "Failure messages and notes",
        "rest": "{n} more untouched tests pass on both sides.",
        "added": "➕ Regression test added (fails before, passes after, checked by the same gate)",
        "rejected": "No generated test passed the gate: {why}",
    },
}


def _inline(text, limit: int = 160) -> str:
    """Test IDs and messages come from the change under review: keep them inert in Markdown."""
    text = " ".join(str(text).split()).replace("`", "'").replace("|", "\\|")
    return "`" + (text if len(text) <= limit else text[:limit] + "…") + "`"


def render(result: dict, lang: str = "zh") -> str:
    """Markdown for a pull request comment or a CI job summary."""
    t = _TEXT[lang]
    shown = [r for r in result["tests"] if r["changed"] or r["verdict"] in ("valid", "regression", "still_failing")]
    rest = sum(r["verdict"] == "no_signal" for r in result["tests"] if r not in shown)
    out = [f"### {t['title']}", "", f"**{t[result['verdict']]}**"]
    if shown:
        out += ["", "| " + " | ".join(t["head"]) + " |", "|---|---|---|---|"]
        for r in shown:
            label = t["row"]["weak" if r.get("weak") else "old_failure"
                             if r["verdict"] == "still_failing" and not r["changed"] else r["verdict"]]
            out.append(f"| {_inline(r['id'])} | {r['before'] or '—'} | {r['after'] or '—'} | {label} |")
        notes = [(r["id"], " · ".join(x for x in (r.get("reason"), r.get("note")) if x)) for r in shown]
        notes = [(test, text) for test, text in notes if text]
        if notes:
            out += ["", f"{t['why']}", ""] + [f"- {_inline(test)}: {_inline(text, 300)}" for test, text in notes]
    if rest:
        out += ["", t["rest"].format(n=rest)]
    made = result.get("generated")
    if made and made["status"] == "added":
        out += ["", f"**{t['added']}**", "", "````diff", made["patch"].rstrip("\n"), "````"]
    elif made:
        why = made["agent"].get("stop_reason") or made["status"]
        out += ["", t["rejected"].format(why=_inline(why, 200))]
    return "\n".join(out) + "\n"
