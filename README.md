# testagent — an LLM agent for the testing lifecycle

[回归测试门禁](docs/regression-gate.md) · [v3 选测 Agent 与实验记录](docs/priority-v3.md) · [v2 改动与复现](docs/priority-v2.md) · [v2 replay data](bench/priority_v2.json) · [Scoring script](bench/score_priority_v2.py)

Given a bug report and a repository, the agent reviews the report, retrieves
the relevant code, designs and reviews test cases, chooses test data, writes
an executable test, runs it in a sandbox, triages the outcome (broken test /
wrong expectation / real bug), repairs or redesigns, and finally files a bug
report linked to the requirement it violates.

It is evaluated on **SWT-bench Lite** (Mündler et al., NeurIPS 2024) with the
**official harness**: a generated test counts only if it fails on the original
code and passes once the real fix is applied. The numbers are therefore
comparable to published methods, and nothing about success is self-reported.

| Testing-lifecycle step | Node | LLM or code |
|---|---|---|
| Requirement review | `analyze` | LLM → numbered requirements (expected / observed / constraint), ambiguities, symbols |
| Context | `retrieve` | code: AST lookup of named symbols + BM25 over the repo; picks the test directory (package-aware: the package the issue names wins) and an example test to imitate |
| Test design | `design` | LLM → cases, each traced to requirement ids |
| Test review | `review` | code rules first (a reproduce case exists, ids valid, expectations present), then an LLM reviewer: is every expectation justified by a requirement rather than by the current (buggy) behaviour? |
| Test data | `data` | LLM proposes values; code checks each is a valid Python expression |
| Automated test | `write` | LLM writes the file; code rejects bad paths, syntax errors and overwriting existing files before anything runs |
| Execution | `execute` | code: Docker sandbox, network off, time limit; failing runs repeated to catch flakiness |
| Result triage | `triage` | code decides the obvious (all passed, collection/import errors, timeouts, flaky); the LLM judges each real failure separately; tests that do not reproduce the issue are cut from the file, which is re-run to confirm |
| Fix check | `verify` | LLM writes a candidate fix (search/replace edit blocks over the real source files) from the issue and code **without seeing the tests**; the tests are re-run with it applied: full ID match and a clean pass → confirmed, mixed parameters or invalid evidence → unverified, distinct recovered functions → prune and recheck, persistent failure → refuted |
| Defect report | `report` | LLM bug report: reproduction, expected vs actual, requirement, suspected code locations |

```
analyze → retrieve → design ⇄ review → data → write → execute → triage ─┬─ budget → report
                       ▲                         ▲                        │
                       ├── wrong_expectation / ──┴──── test_error ────────┤
                       │   not_reproduced                                 │ reproduces_issue
                       └──────────── refuted ──────────── verify (candidate fix) → report
```

## Layout

```
src/testagent/
  agent.py      LangGraph state machine: nodes, routing, budgets, final-attempt choice
  schemas.py    Pydantic schema of every step's output (validated; invalid replies are re-asked)
  llm.py        OpenAI-compatible client (llama-server / vLLM / hosted), JSON extraction, retry, disk cache
  rag.py        AST chunking, identifier-aware BM25, symbol lookup, related-test discovery, optional embedding fusion
  sandbox.py    DockerSandbox (SWT-bench instance images) and LocalSandbox (pytest on a temp copy)
  swt.py        adapter over the official harness: instances, image names, test commands, log parsers
  triage.py     rule-based first pass of triage
  oneshot.py    zero-shot baseline (same context, one call)
  runner.py     one task end to end; withholds gold fields from the agent
  fixcheck.py   candidate fix: search/replace edits, overlay run, confirmed / refuted / unverified
  gate.py       regression-test gate for a bug-fix change: run its tests before and after, no model
  serve.py      start llama-server for a model profile, record which model file answered, stop it
  tracing.py    JSONL event log: nodes, LLM calls (tokens, latency, retries), test runs
  service.py    FastAPI: start runs, fetch results, stream events (SSE)
  cli.py        `testagent demo`, `testagent serve`, `testagent prioritize`, `testagent gate`
bench/          prepare (dataset + dev/test split), build_images, run, evaluate (official harness), report
examples/toyshop/  a small repository with a seeded bug, its issue text and the fix
tests/          42 tests (see "What is tested")
```

## Quick start (toy issue, no Docker)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
# an OpenAI-compatible server, e.g. llama.cpp:
#   llama-server -m <coder-model>.gguf -c 65536 -np 2 --port 8080
testagent demo                                   # or: --set llm.base_url=... --set llm.model=...
```

The demo prints every step, the generated test patch, and whether the test
is fail-to-pass against the toy repository's known fix.

## SWT-bench Lite

Requirements of the harness: Docker, x86_64, ~120 GB disk, 16 GB RAM, 8 cores.

```bash
make swt                       # clone + install the official harness into third_party/swt-bench
make prepare                   # data/swt_lite.jsonl with a fixed dev/test split (20 % dev)
make images SPLIT=dev          # build instance images with the harness's own builder
make run  METHOD=agent   SPLIT=dev        # -> runs/agent_dev/predictions.jsonl, trajectories, traces
make eval RUN=agent_dev                   # official harness -> runs/agent_dev/eval.json
```

`bash scripts/pilot.sh` runs the whole chain on a few dev instances. It also
evaluates each instance's own reference tests (`bench/gold.py`): they are
fail-to-pass by construction, so an instance where they do not resolve is
unsolvable in this setup and is reported separately, not as a method failure.

Methods (`--method`): `agent`, `oneshot`, and the ablations `agent_norag`
(no code context; the test location and one example test are still given),
`agent_noreview`, `agent_noexec` (no execution feedback), `agent_nofix` (no candidate-fix check). Any config value can
be overridden: `--set llm.model=... --set agent.max_exec_rounds=3`.

**Protocol.** Prompts and budgets are tuned on the dev split only. Final
numbers come from one run per method on the test split, then

```bash
make report SPLIT=test         # success rate + bootstrap CI, paired Δ vs one-shot, cost, triage precision/recall
```

`report.py` also lists success by issue year: SWE-bench issues are public and
older than current models, so a model may have seen some fixes. The one-shot
baseline uses the same model and context, so the agent-vs-baseline difference
is not explained by memorisation alone.

## API

```bash
testagent serve --port 8000
curl -X POST localhost:8000/runs -H 'content-type: application/json' \
     -d '{"instance_id": "sympy__sympy-20590"}'                 # or {"repo_dir": "...", "issue": "..."}
curl localhost:8000/runs/<run_id>                               # verdict, patch, bug report, attempts, usage
curl -N localhost:8000/runs/<run_id>/events                     # live event stream
```

## Design notes

- **No leakage.** The agent sees `instance_id, repo, base_commit, version,
  problem_statement, created_at`. Gold patches, the FAIL_TO_PASS lists and the
  issue comments (`hints_text`, which often discuss the fix) are withheld; the
  instance image has no git remote, so newer commits are not reachable.
- **The oracle problem.** A test written by reading buggy code tends to assert
  the bug. Requirements are extracted from the issue first, every case is
  traced to them, and the reviewer rejects expectations that are not justified
  by an "expected" requirement.
- **Judgement only where needed.** Collection errors, import errors, timeouts,
  flakiness and "everything passed" are decided by rules; the LLM is asked only
  about genuine failures. Each call's output is schema-validated.
- **Fail now, pass after the fix.** A failing test is not yet a reproduction. Triage asks,
  per test, what it would do once the issue is fixed exactly as described; a test that would
  still fail (it pins an error id or message the issue never states, or tests a neighbouring
  API) is classed as a wrong expectation, and design/review rules forbid such assertions.
- **An independent oracle for "passes after the fix".** The real fix is withheld, so the agent
  writes its own candidate fix -- from the issue and code only, never shown the tests, so it
  cannot be bent to fit them -- and re-runs the tests with it (`fixcheck.py`). A reproduction
  the fix confirms is preferred; tests that still fail with it are cut; a fully refuted one is
  redesigned. A fix that does not apply or breaks the code says nothing about the test and
  leaves it unverified. The fix never enters the submission; it is attached to the bug report.
- **The issue text reaches the test writer.** Design and writing see the issue verbatim, not only
  the extracted requirements: a reporter's reproduction snippet (e.g. a final `draw()` call that
  actually hits the bug) is easily lost in a paraphrase.
- **A directory where tests cannot run is abandoned.** If two runs in a row in the chosen test
  directory produce no result at all (e.g. it needs a GIS backend), the next candidate directory
  is used.
- **Submit only reproducing tests.** A generated file counts only if every test in it
  passes after the fix, so one unrelated failing test sinks it. Triage judges each
  failing test; the others are removed (`prune.py`) and the pruned file is run again.
  Assertions on docstrings or source text are rejected before anything runs.
- **Same execution as the evaluation.** In-loop test runs use the harness's own
  image, test command, setup commands and log parser (the verbose command
  variant, which keeps tracebacks).
- **Reproducible.** Temperature 0 and an on-disk response cache keyed by the
  full request; every run writes its full trajectory and event log.

## What is tested

`python -m pytest -q` (42 tests, no Docker or model needed):

- the full graph on the toy repository with a scripted model: repair after a
  broken import (caught by rules, no LLM triage), redesign after a review
  rejection, budget exhaustion keeping the best attempt, never overwriting an
  existing file, the no-execution ablation, the one-shot baseline, pruning of
  unrelated failing tests, rejection of docstring assertions;
- the final test is fail-to-pass against the toy fix;
- `DockerSandbox` script assembly, tar streaming, same-shell setup and exit
  codes, using a fake `docker` executable;
- the OpenAI-compatible client against a mock HTTP server, including caching;
- the API (run, poll, event stream), the report script, patches (`git apply`),
  path safety, retrieval, triage rules, config validation.

The SWT-bench adapter was checked against the harness source (test commands,
setup commands, parsers, image keys). **Not exercised here:** real Docker runs
of SWT-bench images and real model quality — that is what `make run` / `make
eval` measure.

## Gate a bug-fix change on its regression test

A bug fix should come with a test that fails before the fix and passes after it.
`testagent gate` runs the tests of a change on the old code and on the new code and
judges every test ID. The check uses no model.

| Before | After | Verdict |
|---|---|---|
| failed | passed | `valid`: the test demonstrates the fix |
| passed | passed | `no_signal`: the test does not notice the change |
| failed | failed | `still_failing`: wrong test, or the bug is not fixed |
| passed | failed | `regression`: the change broke this test |

Try it on the bundled toy repository. The output is JSON, and `comment.md`
holds the text for a pull request comment.

```bash
testagent gate --base examples/toyshop/repo --patch examples/toyshop/prs/fix_with_test.patch --markdown comment.md --lang en
testagent gate --base examples/toyshop/repo --patch examples/toyshop/prs/fix_with_blind_test.patch --enforce
```

For your own project pass two checkouts with `--base` and `--head`. Both runs
execute the project's tests, so use a disposable runner without secrets. A timeout,
a flaky outcome, a skipped test or a file that cannot be collected on the old code
is `unverified` and never counts as evidence. With `--issue ISSUE.md --generate`
the agent writes a test when none is valid. The change under review replaces the
self-written candidate fix as the oracle, and a generated test is offered only if
it passes the same gate. See the [Chinese guide](docs/regression-gate.md) for the
rules, the GitHub Actions workflow and what has not been verified yet.

Replayed over 60 merged fix commits of more-itertools and click
(`bench/gate_history.py`, records in `bench/gate_history.json`): 9 touch no
executable code, 40 carry a valid regression test, and 11 do not. A manual review
of those 11 found 5 behaviour fixes without a test that demonstrates them. The
other 6 are typing, refactoring or release changes with "fix" in the title.

## Prioritize the first pytest batch for a pull request

Use two checkouts of a Python project and a list of current pytest node IDs.
By default the ranker works offline. Neither mode imports the target project or runs its tests.
It combines changes in string literals, test function edits, identifiers and
optional line coverage from the base revision. Scores order the first batch.
They are not probabilities. Always keep your full CI job.

From this repository, with TestAgent installed, use the following commands.
Only run pytest collection on a trusted checkout or in an isolated runner.
Collection executes project code.

```bash
BASE=/path/to/base
HEAD_DIR=/path/to/proposed
(cd "$HEAD_DIR" && python -m pytest --collect-only -q) > nodes.txt &&
testagent prioritize --base "$BASE" --head "$HEAD_DIR" --tests nodes.txt --budget 10 > first.json
```

Add `--agent` to let the configured model review ten candidates and request one
additional search across collected Python tests. This sends diff and test
excerpts to the configured endpoint. Check `review.status` for a fallback.
Use the returned order even when static scores differ. See the
[Chinese guide](docs/priority-v3.md) and [paired results](bench/priority_v3.json).

```bash
testagent prioritize --agent --base "$BASE" --head "$HEAD_DIR" --tests nodes.txt --budget 2
python3 bench/score_priority_v3.py
```

The tests file may also be a JSON array of exact pytest IDs or an object keyed
by ID. Optional `--coverage base.json` accepts a mapping from each original node
ID to source paths and the 1-based lines executed on the base revision.

```json
{"tests/test_math.py::test_total[1]": {"src/math_ops.py": [1, 4, 9]}}
```

Read `tests[].id` as separate arguments to pytest. Never evaluate node IDs
as shell commands. For example, run this from the directory containing
`first.json` with the proposed checkout as its argument.

```bash
python - "$HEAD_DIR" <<'PY'
import json, subprocess, sys
with open("first.json") as stream:
    plan = json.load(stream)
ids = [item["id"] for item in plan["tests"]] if plan["mode"] == "prioritize" else []
raise SystemExit(subprocess.call([sys.executable, "-m", "pytest", "-q", "--", *ids], cwd=sys.argv[1]))
PY
```

For `full_suite` or any collection or ranking error, use the regular full
suite. A short batch cannot certify a change. Only discoverable Python
functions and class methods can be ranked. Non-Python doctests, dynamically
generated tests, non-Python changes, and ignored work, build and dependency
directories can be missed. Generated coverage is optional. The CLI does not
collect it automatically.

See [the four-PR comparison](docs/priority.md) for test IDs, selection budgets and limitations.
