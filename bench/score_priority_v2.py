"""Audit saved top-k results, or recompute one v2 list on supplied snapshots."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[1]
BUDGETS = (1, 2, 5, 10)


def label(row):
    return f"{row['repo']}#{row['pr']}"


def validate(rows):
    if len({label(row) for row in rows}) != len(rows):
        raise ValueError("Repeated PR in comparison")
    for row in rows:
        failures = row["ci_failures"]
        if not failures or len(set(failures)) != len(failures):
            raise ValueError(f"Invalid CI evidence for {label(row)}")
        for method, ids in row["predictions"].items():
            if len(ids) != 10 or len(set(ids)) != 10:
                raise ValueError(f"Invalid batch for {label(row)} / {method}")
            local = set(row["local_failures"][method])
            if not local.issubset(ids):
                raise ValueError(f"Unexpected test ID for {label(row)} / {method}")
            difference = local ^ (set(ids) & set(failures))
            if difference:
                print("Local/CI difference", label(row), method, sorted(difference))


def summarize(rows):
    for cohort in ("development", "diagnostic", "holdout"):
        group = [r for r in rows if r["cohort"] == cohort]
        print(f"\n{cohort}    PRs={len(group)}    CI failing IDs={sum(len(r['ci_failures']) for r in group)}")
        print("method             @1   @2   @5  @10    PR hits at 2/10")
        for method in ("v1", "first_pass", "v2", "codex"):
            if not all(method in r["predictions"] for r in group):
                continue
            hits = [[len(set(r["predictions"][method][:k]).intersection(r["ci_failures"]))
                     for k in BUDGETS] for r in group]
            totals = [sum(column) for column in zip(*hits)]
            pr_hits = [sum(bool(row[i]) for row in hits) for i in (1, 3)]
            print(f"{method:16}", "".join(f"{v:5}" for v in totals), "     ", *pr_hits)
        for row in group:
            print(" ", label(row), "v2 hit ranks", [
                i for i, node in enumerate(row["predictions"]["v2"], 1)
                if node in row["ci_failures"]])
    print("\nCLI seconds, median of per-PR medians")
    for method in ("v1", "v2"):
        print(method, round(median(median(r["seconds"][method]) for r in rows), 3))


def replay(row, args):
    sys.path.insert(0, str(ROOT / "src"))
    from testagent.priority import prioritize, read_ids

    ids = read_ids(args.tests)
    digest = hashlib.sha256(("\n".join(sorted(ids)) + "\n").encode()).hexdigest()
    if digest != row["node_ids_sha256"]:
        raise SystemExit("Collected test IDs differ from this PR's recorded input")
    if bool(args.coverage) != row["coverage_available"]:
        raise SystemExit("Use the same baseline coverage input as the original run")
    coverage = json.loads(args.coverage.read_text()) if args.coverage else None
    plan = prioritize(args.base, args.head, ids, 10, coverage)
    if [entry["id"] for entry in plan["tests"]] != row["predictions"]["v2"]:
        raise SystemExit("Top ten differ from the recorded v2 ranking")
    print("Matched all ten v2 IDs in order for", label(row))


def main():
    rows = json.loads(Path(__file__).with_name("priority_v2.json").read_text())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-case", choices=[label(r) for r in rows])
    for key in ("base", "head", "tests", "coverage"):
        parser.add_argument("--" + key, type=Path)
    args = parser.parse_args()
    validate(rows)
    if args.verify_case:
        if not (args.base and args.head and args.tests):
            parser.error("provide --base, --head and --tests")
        replay(next(row for row in rows if label(row) == args.verify_case), args)
    else:
        summarize(rows)


if __name__ == "__main__":
    main()
