"""Prioritize an initial pytest batch without importing either checkout."""
from __future__ import annotations

import ast
from collections import Counter
from difflib import SequenceMatcher
import json
import math
import os
from pathlib import Path
import re
from typing import Iterable

_IGNORE = {".git", ".venv", "venv", "__pycache__", "node_modules", "build", "dist",
           ".tox", ".nox", ".cache", "work", "runs", "third_party"}
_FUNC = (ast.FunctionDef, ast.AsyncFunctionDef)
_WORD = re.compile(r"[a-zA-Z0-9]+")
_STOP = set("a the if not is test self def for or to in and of return none true false with import from assert pytest as else".split())


def _terms(text):
    return {v for v in _WORD.findall(text.lower()) if len(v) >= 3 and v not in _STOP}


def _phrases(tree):
    """Tokenize literals, so regex escapes and adjacent Python strings match."""
    result = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            words = _WORD.findall(n.value.lower())
            for width in (3, 4):
                result.update(zip(*(words[i:] for i in range(width))))
    return result


def _paths(root):
    for parent, children, names in os.walk(root):
        children[:] = [d for d in children if d not in _IGNORE and not d.startswith(".")]
        for name in names:
            p = Path(parent, name)
            if name.endswith(".py") and not p.is_symlink():
                yield p.relative_to(root).as_posix()


def _tree(root, rel):
    p = root / rel
    if not p.is_file():
        return "", ast.Module(body=[], type_ignores=[])
    if p.is_symlink() or not p.resolve().is_relative_to(root):
        raise ValueError(f"unsafe path: {rel}")
    text = p.read_text(encoding="utf-8-sig")
    return text, ast.parse(text, filename=rel)


def _functions(tree, prefix=""):
    for node in tree.body:
        if isinstance(node, _FUNC):
            yield prefix + node.name, node
        elif isinstance(node, ast.ClassDef):
            yield from _functions(node, prefix + node.name + "::")


def read_ids(path: Path) -> list[str]:
    """Accept a JSON list, a mapping keyed by node ID, or pytest -q --collect-only."""
    text = path.read_text()
    if text.lstrip().startswith(("[", "{")):
        items = json.loads(text)
        if not isinstance(items, (list, dict)):
            raise ValueError("expected an array or mapping of test IDs")
        return list(items)
    return [line for line in text.splitlines() if any(s in line for s in (".py::", ".txt::", ".rst::"))]


def prioritize(base: Path, head: Path, ids: Iterable[str], budget: int = 10,
               coverage: dict | None = None) -> dict:
    """Use exact, current pytest IDs. An empty shortlist means run the full suite."""
    base, head = base.resolve(), head.resolve()
    if budget < 1 or not base.is_dir() or not head.is_dir():
        raise ValueError("provide two source directories and a positive budget")
    if coverage is not None and not isinstance(coverage, dict):
        raise ValueError("expected a coverage mapping")
    groups = {}
    for key in ids:
        if not isinstance(key, str) or not key.strip() or "\n" in key:
            raise ValueError("invalid test ID")
        file, sep, name = key.partition("::")
        if not sep or not name or not file.endswith((".py", ".txt", ".rst")) or file.startswith("-") or Path(file).is_absolute() or ".." in Path(file).parts:
            raise ValueError(f"expected a relative pytest node ID: {key!r}")
        groups.setdefault(file, {})[key] = name.partition("[")[0]
    if not groups:
        raise ValueError("no pytest node IDs supplied")

    def report(reason, choices=()):
        return {"mode": "prioritize" if choices else "full_suite", "reason": reason,
                "total": sum(map(len, groups.values())), "tests": list(choices),
                "requires_full_ci": True}

    changed_lines, changed_terms, removed, added = {}, Counter(), set(), set()
    paths = set(_paths(base)) | set(_paths(head))
    for rel in sorted(paths - groups.keys()):
        if Path(rel).name.startswith("test_") or rel.endswith(("_test.py", "conftest.py")):
            continue
        a, b = base / rel, head / rel
        if a.is_file() and b.is_file() and not a.is_symlink() and not b.is_symlink() and a.read_bytes() == b.read_bytes():
            continue
        old, old_tree = _tree(base, rel)
        new, new_tree = _tree(head, rel)
        old_phrases, new_phrases = _phrases(old_tree), _phrases(new_tree)
        removed.update(old_phrases - new_phrases)
        added.update(new_phrases - old_phrases)
        before, after = old.splitlines(), new.splitlines()
        affected = set()
        for op, i, j, k, m in SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
            if op == "equal":
                continue
            affected.update(range(i+1, j+1) if j > i else [i, i+1])
            changed_terms.update(_terms(" ".join(before[i:j] + after[k:m])))
        changed_lines[rel] = affected

    candidates, freq = {}, Counter()
    for file, tests in groups.items():
        if not file.endswith(".py"):
            continue
        if file not in paths or not (head / file).is_file():
            return report("incomplete checkout or stale test list")
        old, previous = _tree(base, file)
        new, current = _tree(head, file)
        original = dict(_functions(previous))
        functions = dict(_functions(current))
        lines = new.splitlines()
        for name in sorted(set(tests.values())):
            node = functions.get(name)
            if node is None:
                continue
            start = min([node.lineno] + [d.lineno for d in node.decorator_list])
            body = " ".join(lines[start-1:node.end_lineno])
            terms = _terms(body)
            freq.update(terms)
            edited = name not in original or ast.dump(original[name]) != ast.dump(node)
            candidates[file, name] = (edited, old != new, terms, _phrases(node))
    ranked = []
    for file, tests in groups.items():
        for key, name in tests.items():
            info = candidates.get((file, name))
            if not info:
                continue
            edited, file_changed, terms, phrases = info
            lost, gained = phrases & removed, phrases & added
            hist = (coverage or {}).get(key, {})
            hits = sum(len(lines.intersection(hist.get(f, []))) for f, lines in changed_lines.items())
            overlap = terms & changed_terms.keys()
            lexical = sum(1 / math.sqrt(freq[t]) for t in overlap)
            score = (12 * min(4, len(lost)) + 4 * min(3, len(gained)) + 8 * edited +
                     1.5 * file_changed + min(5, lexical) + min(5, math.log2(1 + hits)))
            if score:
                ranked.append((score, key, name, file, {"removed_phrases": len(lost),
                               "new_phrases": len(gained), "edited": edited, "changed_file": file_changed,
                               "covered_lines": hits, "shared_terms": len(overlap)}))
    if not ranked:
        return report("no matching evidence")
    # Diversify the first batch while keeping strong parameterized matches together.
    picked, counts = [], Counter()
    for score, key, name, file, factors in sorted(ranked, key=lambda r: (-r[0], r[1])):
        group = (file, name)
        adjusted = score / (1 + counts[group] * 0.35)
        counts[group] += 1
        picked.append({"id": key, "score": round(adjusted, 5), "signals": factors})
    picked.sort(key=lambda r: (-r["score"], r["id"]))
    return report("early feedback only", picked[:budget])
