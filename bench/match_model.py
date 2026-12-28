#!/usr/bin/env python3
"""Find which model profile reproduces an earlier run.

    python bench/match_model.py --reference agent_test60_final --profiles qwen38-27b-q8 qwen38-27b-ab-q4

A run records the model name it sent, not the model file that answered. This
script starts each profile of configs/models.yaml in turn and asks it the first
question of the pipeline -- the issue analysis, which needs no repository and no
Docker -- for a few instances of the reference run, with the response cache off.
It then compares the answers with the ones saved in that run's trajectories. At
temperature 0 the same model file gives the same or nearly the same answer.
"""
import argparse
import difflib
import json
from pathlib import Path

from common import ROOT, load_tasks
from testagent.agent import TestAgent
from testagent.config import load
from testagent.llm import OpenAICompatLLM
from testagent.runner import public_view
from testagent.serve import serving


def similarity(a, b) -> float:
    text = [json.dumps(x, sort_keys=True, ensure_ascii=False) for x in (a, b)]
    return difflib.SequenceMatcher(None, *text, autojunk=False).ratio()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--reference", required=True, help="run name under runs/, or a run directory")
    ap.add_argument("--profiles", nargs="+", required=True)
    ap.add_argument("--models", default=str(ROOT / "configs" / "models.yaml"))
    ap.add_argument("--tasks", default="data/swt_lite.jsonl")
    ap.add_argument("--ids", nargs="*", default=None, help="instances to ask about (default: the first --n)")
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--log-dir", default=str(ROOT / "runs" / "match_model"))
    ap.add_argument("--config", default=None)
    ap.add_argument("--set", action="append", default=[], metavar="section.key=value")
    a = ap.parse_args(argv)

    run = Path(a.reference) if Path(a.reference).is_dir() else ROOT / "runs" / a.reference
    saved = {}
    for path in sorted((run / "trajectories").glob("*.json")):
        analysis = json.loads(path.read_text()).get("analysis")
        if analysis and (not a.ids or path.stem in a.ids):
            saved[path.stem] = analysis
    tasks = [t for t in load_tasks(a.tasks, "all", list(saved)) if t["instance_id"] in saved]
    tasks = tasks if a.ids else tasks[:a.n]
    if not tasks:
        ap.error(f"no instance of {run} has a saved analysis and a task in {a.tasks}")

    scores = {}
    for profile in a.profiles:
        try:
            with serving(profile, a.models, Path(a.log_dir) / f"{profile}.log") as served:
                cfg = load(a.config, a.set)
                cfg.llm.base_url, cfg.llm.model, cfg.llm.cache_dir = served["base_url"], served["alias"], None
                agent = TestAgent(OpenAICompatLLM(cfg.llm), None, None, cfg.agent)
                ratios = [similarity(saved[t["instance_id"]], agent.analyze({"task": public_view(t)})["analysis"])
                          for t in tasks]
        except Exception as exc:                             # noqa: BLE001 -- try the other profiles
            print(f"{profile}: failed -- {type(exc).__name__}: {str(exc).splitlines()[0][:200]}")
            continue
        scores[profile] = (sum(r == 1.0 for r in ratios), sum(ratios) / len(ratios), served["model"])
        print(f"{profile}: {scores[profile][0]}/{len(ratios)} identical, mean similarity {scores[profile][1]:.3f}")
    if not scores:
        raise SystemExit("no profile could be compared")
    best = max(scores, key=lambda name: scores[name][:2])
    exact = scores[best][0] == len(tasks)
    print(("reproduces the reference: " if exact else "no profile is identical; closest: ") + best)
    print(json.dumps({"reference": run.name, "instances": [t["instance_id"] for t in tasks], "best": best,
                      "identical": exact, "model": scores[best][2]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
