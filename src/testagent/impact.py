"""Static links from tests to changed functions through module-local helpers."""
from __future__ import annotations

import ast
from collections import defaultdict, deque
from pathlib import PurePosixPath

_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


def changed_symbols(path: str, before: ast.Module, after: ast.Module) -> set[str]:
    """Return changed module-level functions under a flat or src layout."""
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts and parts[0] == "src":
        parts.pop(0)
    if parts and parts[-1] == "__init__":
        parts.pop()
    if not parts:
        return set()
    old, new = ({f.name: ast.dump(f) for f in tree.body if isinstance(f, _FUNCTION)}
                for tree in (before, after))
    return {".".join([*parts, name]) for name in old.keys() | new.keys()
            if old.get(name) != new.get(name)}


def _imports(tree):
    aliases = {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                first = alias.name.split(".")[0]
                aliases[alias.asname or first] = alias.name if alias.asname else first
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                if alias.name != "*":
                    aliases[alias.asname or alias.name] = node.module + "." + alias.name
    return aliases


def _calls(function):
    # A callable passed in by a fixture can shadow an imported name.
    args = function.args
    shadowed = {a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]}
    shadowed.update(a.arg for a in (args.vararg, args.kwarg) if a)
    calls = []
    for item in ast.walk(function):
        if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store):
            shadowed.add(item.id)
        if not isinstance(item, ast.Call):
            continue
        head = item.func
        attrs = []
        while isinstance(head, ast.Attribute):
            attrs.append(head.attr)
            head = head.value
        if isinstance(head, ast.Name):
            calls.append((head.id, tuple(reversed(attrs))))
    return [(name, attrs) for name, attrs in calls if name not in shadowed]


def impact_paths(tree: ast.Module, functions: dict, changed: set[str]) -> dict[str, list[str]]:
    """Find one shortest route per function. Reverse BFS also handles cycles."""
    if not changed:
        return {}
    imports = _imports(tree)
    if not any(symbol == module or symbol.startswith(module + ".")
               for module in imports.values() for symbol in changed):
        return {}
    callers = defaultdict(set)
    paths = {}
    for name, function in sorted(functions.items()):
        for root, attrs in sorted(set(_calls(function))):
            if root in functions:
                if not attrs:
                    callers[root].add(name)
            elif root in imports:
                symbol = ".".join((imports[root], *attrs))
                if symbol in changed:
                    paths.setdefault(name, [symbol])
    queue = deque(paths)
    while queue:
        callee = queue.popleft()
        for name in sorted(callers[callee]):
            if name not in paths:
                paths[name] = [callee, *paths[callee]]
                queue.append(name)
    return paths
