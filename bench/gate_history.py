#!/usr/bin/env python3
"""Replay the regression-test gate over merged bug fixes in a repository's history.

    python bench/gate_history.py --repo ~/src/more-itertools --limit 30 --out runs/gate_more_itertools.json
    python bench/gate_history.py --summary bench/gate_history.json

A candidate is a commit on the first-parent history whose title names a fix and
whose change edits Python source outside the tests. Its first parent is the code
before the change, so a merge commit stands for the whole pull request. The
title of a GitHub merge commit is the first line of its body.

Every candidate is exported twice (before and after) and judged by
``testagent gate``: no model is involved. The script executes the project's own
tests, so run it in an environment you can throw away, with an interpreter that
has the project's test dependencies (``--python``).

``--summary`` only reads saved records and prints the table again.
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

from testagent import gate
from testagent.rag import is_test_path

TITLE = r"\b(fix|fixes|fixed|bugfix|bug)\b"
ORDER = ["valid", "weak", "no_valid_test", "no_tests", "unverified", "still_failing", "regression",
         "no_code_change", "error"]
LABEL = {"valid": "带有效回归测试", "weak": "只有弱证据", "no_valid_test": "带了测试但没测到这次修改",
         "no_tests": "没带测试", "unverified": "无法判定", "still_failing": "改动的测试在修复后仍失败",
         "regression": "修复后有测试由通过变失败", "no_code_change": "不涉及可执行代码", "error": "回放出错"}


def git(repo, *args, text=True):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=text, check=True).stdout


def candidates(repo, ref: str, pattern: str, scan: int):
    """Fix commits on the first-parent history, newest first."""
    wanted = re.compile(pattern, re.I)
    log = git(repo, "log", "--first-parent", f"-n{scan}", "--date=short", "--format=%H%x1f%P%x1f%ad%x1f%s%x1f%b%x1e", ref)
    for entry in log.split("\x1e"):
        if not entry.strip():
            continue
        sha, parents, date, subject, body = entry.strip("\n").split("\x1f")
        body = [line.strip() for line in body.splitlines() if line.strip()]
        title = body[0] if subject.startswith("Merge pull request") and body else subject
        if not parents or title.lower().startswith("revert") or not wanted.search(title):
            continue
        changed = git(repo, "diff", "--name-only", f"{sha}^1", sha).splitlines()
        if any(path.endswith(".py") and not is_test_path(path) for path in changed):
            yield {"sha": sha, "date": date, "title": title}


def export(repo, sha: str, dest: Path):
    dest.mkdir(parents=True)
    subprocess.run(["tar", "-x", "-C", str(dest)], input=git(repo, "archive", sha, text=False), check=True)


def replay(repo, item: dict, python: str, timeout: int) -> dict:
    started = time.time()
    with tempfile.TemporaryDirectory(prefix="testagent_history_") as tmp:
        base, head = Path(tmp) / "base", Path(tmp) / "head"
        try:
            export(repo, item["sha"] + "^1", base)
            export(repo, item["sha"], head)
            result = gate.check(base, head, python=python, timeout=timeout)
        except Exception as exc:                                    # noqa: BLE001 -- keep the batch going
            return {**item, "verdict": "error", "error": f"{type(exc).__name__}: {exc}"[:300]}
    rows = result["tests"]
    # keep what a reader needs to check a verdict by hand, not hundreds of untouched passing tests
    evidence = [{k: r[k] for k in ("id", "before", "after", "verdict", "weak", "reason", "note") if k in r}
                for r in rows if r["changed"] or r["verdict"] in ("valid", "regression")]
    return {**item, "verdict": result["verdict"], "seconds": round(time.time() - started, 1),
            "changed": result["changed"], "rows": dict(Counter(r["verdict"] for r in rows)),
            "evidence": evidence[:40]}


def table(records: list[dict]) -> str:
    """One row per repository plus a total. A fix without a valid test is the gap the gate reports."""
    names = [v for v in ORDER if any(x["verdict"] == v for r in records for x in r["results"])]
    lines = ["| 仓库 | 修复数 | " + " | ".join(LABEL[v] for v in names) + " |", "|---|---:|" + "---:|" * len(names)]
    total = Counter()
    for record in records:
        count = Counter(x["verdict"] for x in record["results"])
        total += count
        lines.append(f"| {record['repo']} | {sum(count.values())} | " + " | ".join(str(count[v]) for v in names) + " |")
    if len(records) > 1:
        lines.append(f"| 合计 | {sum(total.values())} | " + " | ".join(str(total[v]) for v in names) + " |")
    judged = sum(total[v] for v in ("valid", "weak", "no_valid_test", "no_tests"))
    gap = total["no_valid_test"] + total["no_tests"]
    if judged:
        lines += ["", f"能判定的 {judged} 个修复里，{gap} 个没有有效回归测试（{gap / judged:.0%}），"
                      f"{total['weak']} 个只有弱证据。"]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", type=Path, help="local clone with enough history")
    ap.add_argument("--name", help="name in the report (default: directory name)")
    ap.add_argument("--ref", default="HEAD")
    ap.add_argument("--limit", type=int, default=30, help="fixes to replay")
    ap.add_argument("--scan", type=int, default=600, help="first-parent commits to look through")
    ap.add_argument("--match", default=TITLE, help="regular expression a fix title must contain")
    ap.add_argument("--python", default=sys.executable, help="interpreter with the project's test dependencies")
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--out", type=Path, help="write the record here (JSON)")
    ap.add_argument("--summary", type=Path, nargs="+", help="print the table for saved records and exit")
    a = ap.parse_args(argv)
    if a.summary:
        records = [r for path in a.summary for r in json.loads(path.read_text(encoding="utf-8"))]
        print(table(records))
        return
    if not a.repo:
        ap.error("--repo or --summary is required")
    version = subprocess.run([a.python, "-c", "import sys, pytest; print(sys.version.split()[0], pytest.__version__)"],
                             capture_output=True, text=True).stdout.split()
    record = {"repo": a.name or a.repo.resolve().name, "ref": git(a.repo, "rev-parse", a.ref).strip(),
              "selection": {"match": a.match, "first_parent_commits_scanned": a.scan, "limit": a.limit},
              "python": version[0] if version else None, "pytest": version[1] if len(version) > 1 else None,
              "results": []}
    for item in candidates(a.repo, a.ref, a.match, a.scan):
        if len(record["results"]) >= a.limit:
            break
        result = replay(a.repo, item, a.python, a.timeout)
        record["results"].append(result)
        print(f"{result['sha'][:7]} {result['date']} {result['verdict']:<14} {result.get('seconds', 0):6.1f}s  "
              f"{result['title'][:80]}", file=sys.stderr, flush=True)
        if a.out:                                                   # a long batch survives an interruption
            a.out.parent.mkdir(parents=True, exist_ok=True)
            a.out.write_text(json.dumps([record], indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(table([record]))


if __name__ == "__main__":
    main()
