"""Score saved choices, replay a review, or evaluate a configured model on local inputs."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from time import perf_counter

from score_priority_v2 import validate

ROOT = Path(__file__).resolve().parents[1]


def evaluate(row, path, args):
    from testagent.config import load
    from testagent.llm import ScriptedLLM
    from testagent.priority import read_ids
    from testagent.priority_agent import prioritize_with_agent, review_client

    ids = read_ids(path / "ids.json")
    digest = hashlib.sha256(("\n".join(sorted(ids)) + "\n").encode()).hexdigest()
    if digest != row["node_ids_sha256"]:
        raise ValueError(f"Test list mismatch in {path}")
    if args.live:
        cfg = load(args.config, args.set)

        def client():
            return review_client(cfg.llm)
    else:
        replies = [json.dumps(d) for d in row["codex_review_replies"]]

        def client():
            return ScriptedLLM({"review_priority": replies})

    start = perf_counter()
    plan = prioritize_with_agent(path / "before", path / "after", ids, client_factory=client)
    elapsed = perf_counter() - start
    review = plan["review"]
    choices = [r["id"] for r in plan["tests"]]
    if review["baseline"] != row["predictions"]["v2"]:
        raise ValueError(f"Static order mismatch in {path}")
    if args.live:
        row["predictions"]["live"] = choices
        print(json.dumps(dict(pr=row["pr"], model=cfg.llm.model, elapsed=round(elapsed, 3),
                              ids=choices, review=review)), flush=True)
    elif (choices != row["predictions"]["v3"] or review["status"] != row["review_status"]
          or review["turns"] != len(replies)):
        raise ValueError(f"Review replay mismatch in {path}")
    else:
        print("Replayed", row["pr"], review["status"])


def summarize(group):
    print(f"PRs={len(group)}  CI failing IDs={sum(len(r['ci_failures']) for r in group)}")
    print("method    @1  @2  @5 @10  PR hits @2")
    for method in group[0]["predictions"]:
        hits = [[len(set(r["predictions"][method][:k]).intersection(r["ci_failures"]))
                 for k in (1, 2, 5, 10)] for r in group]
        print(f"{method:8}", "".join(f"{sum(c):4}" for c in zip(*hits)),
              "   ", sum(x[1] > 0 for x in hits))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, help="parent of PR_NUMBER/{before,after,ids.json}")
    parser.add_argument("--pr", type=int, help="restrict to one PR")
    parser.add_argument("--live", action="store_true", help="send source snippets to configured LLM")
    parser.add_argument("--config")
    parser.add_argument("--set", action="append", default=[])
    args = parser.parse_args()
    if args.live and not args.inputs:
        parser.error("--live requires --inputs")
    if not args.live and (args.config or args.set):
        parser.error("model configuration requires --live")
    rows = json.loads((ROOT / "bench/priority_v3.json").read_text(encoding="utf-8"))
    if args.pr is not None:
        rows = [row for row in rows if row["pr"] == args.pr]
        if not rows:
            parser.error("unknown PR")
    validate(rows)
    if args.inputs:
        sys.path.insert(0, str(ROOT / "src"))
        for row in rows:
            evaluate(row, args.inputs / str(row["pr"]), args)
    for cohort in ("new", "previous"):
        group = [r for r in rows if r["cohort"] == cohort]
        if group:
            print(cohort)
            summarize(group)


if __name__ == "__main__":
    main()
