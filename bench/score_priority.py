"""Compute per-ID recall from archived ten-test predictions. No project code is run."""
import json
from pathlib import Path
from statistics import median


def main():
    rows = json.loads(Path(__file__).with_name("priority_replay.json").read_text())
    methods = ("testagent", "codex")
    budgets = (1, 2, 5, 10)
    totals = {name: [0] * len(budgets) for name in methods}
    denominator = 0
    for row in rows:
        failures = set(row["ci_failures"])
        denominator += len(failures)
        print(f'{row["repo"]}#{row["pr"]}  failures={len(failures)}  '
              f'median_rank_seconds={median(row["cli_seconds"]):.3f}')
        for name in methods:
            ids = row[name]
            if len(ids) != 10 or len(set(ids)) != len(ids):
                raise ValueError(f"Expected ten distinct node IDs for {name}")
            hits = [len(failures.intersection(ids[:k])) for k in budgets]
            print(f"  {name:10s}  ranks",
                  sorted(i for i, key in enumerate(ids, 1) if key in failures))
            totals[name] = [a + b for a, b in zip(totals[name], hits)]
    print(f"Individual failing IDs found, denominator {denominator}, budgets {budgets}")
    for name, hits in totals.items():
        print(f"  {name:10s}", *hits)


if __name__ == "__main__":
    main()
