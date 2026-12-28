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

from .impact import changed_symbols, impact_paths

_IGNORE = {".git", ".venv", "venv", "__pycache__", "node_modules", "build", "dist",
           ".tox", ".nox", ".cache", "work", "runs", "third_party"}
_FUNC = (ast.FunctionDef, ast.AsyncFunctionDef)
_WORD = re.compile(r"[a-zA-Z0-9]+")
_STOP = set("a the if not is test self def for or to in and of return none true false with import from assert pytest as else".split())


def _terms(text):
    return {v for v in _WORD.findall(text.lower()) if len(v) >= 3 and v not in _STOP}


def _grams(text):
    words = _WORD.findall(text.lower())
    for width in (3, 4):
        yield from zip(*(words[i:] for i in range(width)))


def _runtime_phrases(tree):
    """Exclude standalone strings, including module/class/function docstrings."""
    phrases = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Constant) and isinstance(child.value, str):
                phrases.update(_grams(child.value))
    return phrases


def _expectations(node):
    """Extract expected text, without evaluating test data or running regular expressions."""
    assigned, expected = {}, set()

    def add(value):
        if isinstance(value, ast.Name):
            value = assigned.get(value.id)
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            expected.add(value.value)
        elif isinstance(value, (ast.List, ast.Tuple)):
            for item in value.elts:
                add(item)

    # Follow only direct literal bindings, not arbitrary expressions.
    for stmt in node.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    assigned[target.id] = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            assigned[stmt.target.id] = stmt.value
        for part in ast.walk(stmt):
            if isinstance(part, ast.Assert) and isinstance(part.test, ast.Compare):
                comparison = part.test
                if all(isinstance(op, (ast.Eq, ast.In)) for op in comparison.ops):
                    add(comparison.left)
                    for other in comparison.comparators:
                        add(other)
            if isinstance(part, ast.Call):
                name = getattr(part.func, "attr", getattr(part.func, "id", ""))
                if name in {"warns", "raises", "deprecated_call"}:
                    for keyword in part.keywords:
                        if keyword.arg == "match":
                            add(keyword.value)
                elif name in {"fnmatch_lines", "re_match_lines", "assertEqual", "assertIn",
                              "assertRegex", "startswith", "endswith"}:
                    for arg in part.args[:2]:
                        add(arg)
    return {gram for literal in expected for gram in _grams(literal)}, len(expected)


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
               coverage: dict | None = None, *, _evidence=None) -> dict:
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

    changed_lines, changed_terms = {}, set()
    old_phrases, new_phrases = set(), set()
    symbols = set()
    paths = set(_paths(base)) | set(_paths(head))
    for rel in sorted(paths - groups.keys()):
        if Path(rel).name.startswith("test_") or rel.endswith(("_test.py", "conftest.py")):
            continue
        a, b = base / rel, head / rel
        if a.is_file() and b.is_file() and not a.is_symlink() and not b.is_symlink() and a.read_bytes() == b.read_bytes():
            continue
        old, old_tree = _tree(base, rel)
        new, new_tree = _tree(head, rel)
        symbols.update(changed_symbols(rel, old_tree, new_tree))
        old_phrases.update(_runtime_phrases(old_tree))
        new_phrases.update(_runtime_phrases(new_tree))
        before, after = old.splitlines(), new.splitlines()
        if _evidence is not None:
            _evidence.change(rel, before, after)
        affected = set()
        for op, i, j, k, m in SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
            if op == "equal":
                continue
            affected.update(range(i+1, j+1) if j > i else [i, i+1])
            changed_terms.update(_terms(" ".join(before[i:j] + after[k:m])))
        changed_lines[rel] = affected

    # Take the difference after joining all changed files. A moved message
    # may disappear from its old module while still shipping in a new one.
    removed = old_phrases - new_phrases
    added = new_phrases - old_phrases
    candidates, freq = {}, Counter()
    routes, fanout = {}, Counter()
    for file, tests in groups.items():
        if not file.endswith(".py"):
            continue
        if file not in paths or not (head / file).is_file():
            return report("incomplete checkout or stale test list")
        new, current = _tree(head, file)
        source = base / file
        unchanged = (source.is_file() and not source.is_symlink()
                     and source.resolve().is_relative_to(base)
                     and source.read_text(encoding="utf-8-sig") == new)
        original = {} if unchanged else dict(_functions(_tree(base, file)[1]))
        functions = dict(_functions(current))
        routes[file] = impact_paths(current, functions, symbols)
        lines = new.splitlines()
        for name in sorted(set(tests.values())):
            node = functions.get(name)
            if node is None:
                continue
            route = routes[file].get(name, [])
            if len(route) > 1:
                fanout[file, route[-2]] += 1
            start = min([node.lineno] + [d.lineno for d in node.decorator_list])
            body = " ".join(lines[start-1:node.end_lineno])
            if _evidence is not None:
                _evidence.test(file, name, lines, start, node.end_lineno)
            terms = _terms(body)
            size = node.end_lineno - start + 1
            freq.update(terms)
            edited = not unchanged and (name not in original or ast.dump(original[name]) != ast.dump(node))
            phrases, assertions = _expectations(node) if old_phrases or new_phrases else (set(), 0)
            candidates[file, name] = (edited, not unchanged, terms, phrases, assertions, size)
    ranked = []
    for file, tests in groups.items():
        for key, name in tests.items():
            info = candidates.get((file, name))
            if not info:
                continue
            edited, file_changed, terms, phrases, assertions, size = info
            lost, gained = phrases & removed, phrases & added
            hist = (coverage or {}).get(key, {})
            hits = sum(len(lines.intersection(hist.get(f, []))) for f, lines in changed_lines.items())
            overlap = terms & changed_terms
            lexical = math.fsum(1 / math.sqrt(freq[t]) for t in overlap)
            # A long implementation message copied into a test should not
            # outweigh a shorter stale expectation. Count evidence, not length.
            preserved = phrases & old_phrases & new_phrases
            # Long setups have more chances to share words. Count the strongest
            # expectation once, even if a message has both old and new fragments.
            lexical /= math.sqrt(1 + size / 10)
            expectation = max(4 * bool(gained), 3 * edited * bool(preserved))
            expectation /= math.sqrt(max(1, assertions))
            route = routes[file].get(name, [])
            # A shared helper can break a whole family of unchanged tests.
            # Count independent test functions, not parameter variants.
            callers = fanout[file, route[-2]] if len(route) > 1 else 0
            impact = (8 + min(8, 2 * math.log2(1 + callers))) if route else 0
            score = (impact + 24 * bool(lost) + 9 * edited + 1.5 * file_changed + expectation
                     + min(4, lexical) + min(5, math.log2(1 + hits)))
            if score:
                ranked.append((score, key, name, file, {"call_path": route, "helper_fanout": callers,
                               "removed_phrases": len(lost),
                               "new_phrases": len(gained), "preserved_phrases": len(preserved),
                               "expectation_literals": assertions, "test_lines": size,
                               "edited": edited, "changed_file": file_changed,
                               "covered_lines": hits, "shared_terms": len(overlap)}))
    if not ranked:
        return report("no matching evidence")
    # Diversify the first batch while keeping strong parameterized matches together.
    picked, counts = [], Counter()
    for score, key, name, file, factors in sorted(ranked, key=lambda r: (-r[0], r[1])):
        group = (file, name)
        penalty = 0.12 if factors["removed_phrases"] else 0.35
        adjusted = score / (1 + counts[group] * penalty)
        counts[group] += 1
        picked.append({"id": key, "score": round(adjusted, 5), "signals": factors})
    picked.sort(key=lambda r: (-r["score"], r["id"]))
    return report("early feedback only", picked[:budget])
