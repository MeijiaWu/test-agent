# Prioritizing the first ten pytest cases

A small retrospective comparison on four public pull requests with known CI failures.
The question is how early each method selects the failing pytest node IDs.
All four were chosen for having failures, so the sample cannot estimate
performance on a typical PR or justify skipping a full suite.

| Linux Python 3.12 job | Available IDs | TestAgent hit ranks | Codex hit ranks | Median CLI seconds |
|---|---:|---|---|---:|
| [Click #3924](https://github.com/pallets/click/actions/runs/48370253098/job/148540237416) | 2,728 | 5, 8 | 1, 2 | 1.03 |
| [Werkzeug #3357](https://github.com/pallets/werkzeug/actions/runs/51209072138/job/158170849045) | 1,017 | 1 | 1 | 0.41 |
| [pytest #15683](https://github.com/pytest-dev/pytest/actions/runs/51011701092/job/157492880999) | 4,959 | 2, 5 | 1, 2 | 1.99 |
| [pytest #15055](https://github.com/pytest-dev/pytest/actions/runs/51143810462/job/157946541992) | 5,006 | 1 | 1 | 1.84 |

## What was compared

The new CLI ranks tests from two snapshots without calling a model.
The original agent at `cfe0372` had no PR prioritization command.
The earlier standalone experiment on Click combined line-coverage ranking with
changed functions. It missed both failures even with 176 selected cases.
Those misses belong to that experimental script.

For each PR an independent Codex session received the same source snapshots,
the currently available IDs and the same optional baseline coverage. It could
write static analysis scripts. Each session was instructed to stay within its
own directory and avoid the network, project execution and other answers.
This was separation by instructions, without an OS isolation barrier.
Both methods submitted ten distinct current IDs. The primary score is the
fraction of CI failing IDs found within ten picks. Shorter prefixes are
exploratory. The two failures on Click are parameters of one test.

The developer had already seen the Click regression. It motivated using
removed literal sequences as a signal. Click is a development example.
Werkzeug was scored after committing the two selections to local files.
The two pytest cases were added after the scoring formula was set.
One of their failure names appeared in an earlier log excerpt.
The input reader was adapted to tolerate one text doctest per pytest
snapshot. It does not rank those text doctests. None of the above is a
fully blinded benchmark. All eight selected batches were run locally
with pytest. Their failures matched the listed job IDs.

## Recheck the results

Run `python bench/score_priority.py` to score the saved predictions. The
[archived data](../bench/priority_replay.json) includes the original base
and virtual merge commit SHAs, job links, both lists and five measurements
per PR. This command only recomputes the metrics from those records.

To test predictions independently, obtain the exact merge snapshot and its
test dependencies. Run each list as separate pytest arguments on that
snapshot. Match complete node IDs, including all parameter suffixes.
Use a disposable runner without credentials for external code. Original
CI jobs may eventually expire.

The timing includes Python CLI startup, reading inputs and ranking. It
excludes checkout, collection, coverage collection and execution. No
matched Codex timing or billing data was collected. Only Click had prior
line coverage. With a ten-test budget both methods caught six of six IDs.
With two picks TestAgent caught three and Codex caught six. This measures
prioritization alone. It does not measure test generation, diagnosis or
repair quality.
