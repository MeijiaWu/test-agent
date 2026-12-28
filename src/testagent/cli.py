"""Command line.

    testagent demo                      # the bundled toy issue, local sandbox, your LLM server
    testagent serve --port 8000         # HTTP API
    testagent prioritize ...            # rank a first batch of existing tests for a change
    testagent gate --base A --head B    # does the change come with a fail-to-pass test?
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path


TOY = Path(__file__).resolve().parents[2] / "examples" / "toyshop"


def toy_task() -> dict:
    return {"instance_id": "toyshop-1", "repo": "local/toyshop",
            "problem_statement": (TOY / "ISSUE.md").read_text(),
            "local_repo": str(TOY / "repo"), "fix_patch": str(TOY / "fix.patch")}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="testagent")
    ap.add_argument("--config", default=None)
    ap.add_argument("--set", action="append", default=[], metavar="section.key=value")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo", help="run the agent on the bundled toy issue")
    d.add_argument("--method", default="agent")
    s = sub.add_parser("serve", help="start the HTTP API")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--tasks", default="data/swt_lite.jsonl")
    p = sub.add_parser("prioritize", help="rank a first batch of current pytest IDs")
    p.add_argument("--base", type=Path, required=True)
    p.add_argument("--head", type=Path, required=True)
    p.add_argument("--tests", type=Path, required=True)
    p.add_argument("--coverage", type=Path)
    p.add_argument("--budget", type=int, default=10)
    p.add_argument("--agent", action="store_true",
                   help="let the configured LLM review the first batch using source excerpts")
    g = sub.add_parser("gate", help="check that a bug-fix change comes with a fail-to-pass test")
    g.add_argument("--base", type=Path, required=True, help="checkout before the change")
    where = g.add_mutually_exclusive_group(required=True)
    where.add_argument("--head", type=Path, help="checkout with the change")
    where.add_argument("--patch", type=Path, help="unified diff of the change, applied to a copy of --base")
    g.add_argument("--issue", type=Path, help="issue or pull request text, used by --generate")
    g.add_argument("--generate", action="store_true",
                   help="when no test is valid, let the configured LLM write one and gate it")
    g.add_argument("--python", default=sys.executable, help="interpreter with the project's test dependencies")
    g.add_argument("--pythonpath", action="append", default=[], metavar="DIR",
                   help="import root inside the checkout (default: . and src if present)")
    g.add_argument("--timeout", type=int, default=600)
    g.add_argument("--markdown", type=Path, help="also write the comment text to this file")
    g.add_argument("--lang", choices=["zh", "en"], default="zh")
    g.add_argument("--enforce", action="store_true", help="exit 1 without a valid test or with a broken one")
    a = ap.parse_args(argv)
    if a.cmd == "gate":
        return _gate(a, g)
    if a.cmd == "prioritize":
        from .priority import prioritize, read_ids

        try:
            coverage = json.loads(a.coverage.read_text()) if a.coverage else None
            ids = read_ids(a.tests)
            if a.agent:
                from .config import load
                from .priority_agent import prioritize_with_agent, review_client

                cfg = load(a.config, a.set)
                result = prioritize_with_agent(a.base, a.head, ids, a.budget, coverage,
                                               client_factory=lambda: review_client(cfg.llm))
            else:
                result = prioritize(a.base, a.head, ids, a.budget, coverage)
        except (OSError, ValueError, SyntaxError, TypeError, AttributeError) as exc:
            p.error(str(exc))
        print(json.dumps(result, indent=2))
        return
    from .config import load

    cfg = load(a.config, a.set)

    if a.cmd == "demo":
        from .runner import evaluate_local, run_task
        from .tracing import Tracer
        task = toy_task()
        tracer = Tracer()
        tracer.subscribers.append(lambda e: print(f"  [{e['t']:7.2f}s] {e['type']:<10} "
                                                  f"{e.get('node') or e.get('task') or e.get('verdict') or e.get('check') or ''}"))
        res = run_task(task, cfg, a.method, "work", tracer=tracer)
        print("\nverdict:", res["final_verdict"], "|", res["stop_reason"])
        print(res["model_patch"])
        ev = evaluate_local(task, res["final_files"])
        print("fail-to-pass against the known fix:", "RESOLVED" if ev["resolved"] else "not resolved",
              json.dumps({k: ev.get(k) for k in ("before", "after")}))
        print("usage:", json.dumps(res["usage"]))
    elif a.cmd == "serve":
        import uvicorn
        from .service import create_app
        uvicorn.run(create_app(cfg, a.tasks), host=a.host, port=a.port)


def _gate(a, parser):
    from . import gate

    if a.generate and not a.issue:
        parser.error("--generate needs --issue")
    with tempfile.TemporaryDirectory(prefix="testagent_head_") as tmp:
        try:
            head = a.head or gate.patched_copy(a.base, a.patch.read_text(), Path(tmp) / "head")
            result = gate.check(a.base, head, python=a.python, timeout=a.timeout, pythonpath=a.pythonpath)
            if a.generate and result["verdict"] in ("no_tests", "no_valid_test"):
                from .config import load

                cfg = load(a.config, a.set)
                cfg.sandbox.timeout = a.timeout
                try:
                    result["generated"] = gate.fill(a.base, head, a.issue.read_text(), cfg, python=a.python,
                                                    pythonpath=a.pythonpath)
                except Exception as exc:                 # noqa: BLE001 -- the check above still stands
                    # A model outage must not hide the verdict. Never echo request or response bodies.
                    result["generated"] = {"status": "error", "files": {}, "patch": "", "tests": [],
                                           "agent": {"stop_reason": type(exc).__name__}}
        except (OSError, ValueError, RuntimeError) as exc:
            parser.error(str(exc))
    if a.markdown:
        a.markdown.write_text(gate.render(result, a.lang), encoding="utf-8")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if a.enforce and result["verdict"] in gate.BLOCKING:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
