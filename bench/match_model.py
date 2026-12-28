#!/usr/bin/env python3
"""Find which model reproduces an earlier run.

    python bench/match_model.py --reference agent_test60_final --scan ~ --name qwen
    python bench/match_model.py --reference agent_test60_final --profiles q8 q4

A run records the model name it sent, not the model file that answered. This
script starts one model after the other and asks each the first question of the
pipeline -- the issue analysis, which needs no repository and no Docker -- for a
few instances of the reference run, with the response cache off. It compares the
answers with the ones saved in that run's trajectories. At temperature 0 the
same model file started with the same flags gives the same or nearly the same
answer.

``--scan DIR`` tries every .gguf file found under DIR (``--name`` keeps the ones
whose path contains a word, so a folder name counts too). ``--profiles`` tries profiles of
configs/models.yaml; without either, all profiles of that file are tried. The
server path, flags and the ``before`` / ``after`` commands come from that file.
The last lines print what to put there to make the best match the default.
"""
import argparse
import copy
import difflib
import json
import re
from pathlib import Path

from common import ROOT, load_tasks
from testagent import serve
from testagent.agent import TestAgent
from testagent.config import load
from testagent.llm import OpenAICompatLLM
from testagent.runner import public_view


def similarity(a, b) -> float:
    text = [json.dumps(x, sort_keys=True, ensure_ascii=False) for x in (a, b)]
    return difflib.SequenceMatcher(None, *text, autojunk=False).ratio()


def model_files(folders, word: str | None, min_bytes: int) -> dict[str, Path]:
    """Profile name -> model file. Projector files and the later parts of a split model are not models."""
    found = {}
    for folder in folders:
        for path in sorted(Path(folder).expanduser().rglob("*.gguf")):
            name = path.name.lower()
            if not path.is_file() or "mmproj" in name or re.search(r"-0*[2-9]\d*-of-\d+\.gguf$", name):
                continue
            # the whole path: a model is often named after its quantization and kept in a folder
            # named after the model, e.g. qwen-quant/models/Q4_K_M.gguf
            if (word and word.lower() not in str(path).lower()) or path.stat().st_size < min_bytes:
                continue
            real = path.resolve()
            if real not in found.values():
                label = path.stem
                while label in found:                       # the same file name in two folders
                    label += "_"
                found[label] = real
    return found


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--reference", required=True, help="run name under runs/, or a run directory")
    ap.add_argument("--profiles", nargs="+", default=None, help="profiles of --models (default: all of them)")
    ap.add_argument("--scan", nargs="+", default=None, metavar="DIR", help="try the .gguf files under these folders")
    ap.add_argument("--name", default=None, help="with --scan: only files whose path contains this word")
    ap.add_argument("--min-gb", type=float, default=1.0, help="with --scan: skip smaller files")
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

    try:
        config = copy.deepcopy(serve.read(a.models)) if Path(a.models).is_file() or not a.scan else {}
    except ValueError as exc:
        ap.error(str(exc))
    # The GPU is freed once for the whole comparison, not around every model.
    before, after = config.pop("before", None), config.pop("after", None)
    for spec in (config.get("profiles") or {}).values():
        if spec:
            first, last = spec.pop("before", None), spec.pop("after", None)
            before, after = before or first, after or last
    if a.scan:
        files = model_files(a.scan, a.name, int(a.min_gb * 2 ** 30))
        if not files:
            ap.error("no model file found under " + " ".join(a.scan))
        config["profiles"] = {name: {"model": str(path)} for name, path in files.items()}
        print(f"{len(files)} model file(s) to try:", *(f"  {path}" for path in files.values()), sep="\n")
    names = a.profiles or list(config.get("profiles") or {})

    scores = {}
    serve.run_hook(before, "before")
    try:
        for name in names:
            try:
                with serve.serving(name, config, Path(a.log_dir) / f"{name}.log") as served:
                    cfg = load(a.config, a.set)
                    cfg.llm.base_url, cfg.llm.model, cfg.llm.cache_dir = served["base_url"], served["alias"], None
                    agent = TestAgent(OpenAICompatLLM(cfg.llm), None, None, cfg.agent)
                    ratios = [similarity(saved[t["instance_id"]],
                                         agent.analyze({"task": public_view(t)})["analysis"]) for t in tasks]
            except Exception as exc:                         # noqa: BLE001 -- try the other models
                print(f"{name}: failed -- {type(exc).__name__}: {str(exc).splitlines()[0][:200]}", flush=True)
                continue
            scores[name] = (sum(r == 1.0 for r in ratios), sum(ratios) / len(ratios), served["model"])
            print(f"{name}: {scores[name][0]}/{len(ratios)} identical, mean similarity {scores[name][1]:.3f}",
                  flush=True)
    finally:
        serve.run_hook(after, "after")
    if not scores:
        raise SystemExit("no model could be compared")
    best = max(scores, key=lambda name: scores[name][:2])
    exact = scores[best][0] == len(tasks)
    print(("reproduces the reference: " if exact else "no model is identical; closest: ") + best)
    print(json.dumps({"reference": run.name, "instances": [t["instance_id"] for t in tasks], "best": best,
                      "identical": exact, "model": scores[best][2]}, ensure_ascii=False))
    if "path" in scores[best][2]:
        # the name the reference run sent: with the same model, the same name reuses its cached answers
        sent = load(a.config, a.set).llm.model
        if (run / "config.json").is_file():
            sent = json.loads((run / "config.json").read_text()).get("config", {}).get("llm", {}).get("model", sent)
        print("\nto make it the default, put this in configs/models.yaml:\n"
              f"default: {best}\nprofiles:\n  {best}:\n    model: {scores[best][2]['path']}"
              + (f"\n    alias: {sent}    # reuse the cache of {run.name}" if exact else ""))


if __name__ == "__main__":
    main()
