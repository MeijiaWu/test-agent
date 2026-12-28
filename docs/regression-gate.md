# TestAgent 回归测试门禁

[独立分支](https://github.com/MeijiaWu/test-agent/tree/exp/regression-gate) · [门禁实现](../src/testagent/gate.py) · [测试](../tests/test_gate.py) · [CI 工作流](../.github/workflows/regression-gate.yml) · [真实仓库回放记录](../bench/gate_history.json)

**每个修 bug 的改动，都应带一条"修复前失败、修复后通过"的测试。** `testagent gate` 把改动里的测试在旧代码和新代码上各跑一次，由程序逐条判定，不调用模型。没有有效测试时，可以让现有 Agent 补一条，再用同一道检查验收。

## 判定规则

| 修复前 | 修复后 | 逐条结论 | 含义 |
|---|---|---|---|
| 失败 | 通过 | `valid` | 有效，这条测试证明了修复 |
| 通过 | 通过 | `no_signal` | 没测到这次修改 |
| 失败 | 失败 | `still_failing` | 测试写错，或没修好 |
| 通过 | 失败 | `regression` | 改动弄坏了这条测试 |

- **"修复前"的定义**：旧代码加上改动里的测试侧文件（测试、`conftest.py`、测试数据）。问的是"新测试怎么看旧实现"。
- **按完整测试 ID 判定**：参数化用例不合并。`test_limit[1]` 恢复而 `test_limit[2]` 仍失败时，整体不算有效。
- **失败不一定是证据**：以下情况一律记为 `unverified`，不计入证据。
  - 运行超时，或失败后复跑结果不一致。
  - 测试被跳过，或只在一侧运行。
  - 测试文件在旧代码上无法收集，比如导入了这次才新增的名字。
  - 退出码和逐条结果对不上，比如解析到的测试都通过、pytest 却报告失败。
- **弱证据**：修复前的失败只是因为测试用到了这次改动才新增的名字，或者是夹具报错，标为 `weak`，需要人工确认。新增的名字按源码差异里新出现的标识符判断。由缺陷本身抛出的 `AttributeError` 不算弱证据。
- **子测试**：pytest 9 把 `unittest` 子测试的失败单独列出，父测试仍显示通过。这里把有失败子测试的测试算作失败。
- **不涉及可执行代码的改动**：测试之外只改了文档、注释、文档字符串、类型存根或根目录下的工具配置时，结论是 `no_code_change`，不运行测试。
- **没改动的测试**：同一文件里未改动的测试也会跑。它们前后都通过时不计入结论，被改坏时算 `regression`。

整体结论按下面的顺序取第一个成立的：

| 整体结论 | 条件 | `--enforce` |
|---|---|---|
| `no_code_change` | 测试之外没有可执行代码的变化 | 通过 |
| `regression` | 有测试由通过变为失败 | 退出码 1 |
| `still_failing` | 改动的测试在修复后仍失败 | 退出码 1 |
| `valid` | 至少一条非弱证据的 `valid` | 通过 |
| `weak` | 只有弱证据 | 通过 |
| `unverified` | 改动的测试无法判定 | 通过 |
| `no_valid_test` | 测试都跑了，没有一条 `valid` | 退出码 1 |
| `no_tests` | 改动没有新增或修改测试 | 退出码 1 |

## 三分钟试用

仓库自带的 ToyShop 有一个已知缺陷和三种改动，不需要模型。在仓库根目录安装后运行。

```bash
python -m pip install -e '.[dev]'
testagent gate --base examples/toyshop/repo --patch examples/toyshop/prs/fix_with_test.patch --markdown comment.md
testagent gate --base examples/toyshop/repo --patch examples/toyshop/prs/fix_with_blind_test.patch --markdown comment.md
testagent gate --base examples/toyshop/repo --patch examples/toyshop/fix.patch --markdown comment.md
```

标准输出是 JSON，`comment.md` 是可以直接贴到 PR 的评论。第一条命令的评论如下。

```markdown
### TestAgent · 回归测试检查

**✅ 有效：至少一条测试在修复前失败、修复后通过。**

| 测试 | 修复前 | 修复后 | 结论 |
|---|---|---|---|
| `tests/test_paginate.py::test_default_limit_is_ten` | FAILED | PASSED | ✅ 有效 |

失败信息与说明

- `tests/test_paginate.py::test_default_limit_is_ten`: `assert 50 == 10`

另有 2 条未改动的测试前后都通过。
```

第二条命令的测试显式传了 `limit=10`，没有走到出错的默认值，结论是 `no_valid_test`。第三条命令只有修复没有测试，结论是 `no_tests`。

## 在自己的仓库上使用

准备改动前后的两个目录。两次运行都会执行项目的测试代码，请在不含凭据的隔离环境里运行。

```bash
testagent gate --base /path/to/before --head /path/to/after \
  --python /path/to/project-venv/bin/python --markdown comment.md --enforce
```

- `--python` 指向装好项目测试依赖的解释器，默认是当前解释器。
- `--pythonpath` 指定检出目录里的导入根，可重复。默认是 `.`，存在 `src/` 时再加上 `src`。两侧各自导入自己那份代码。
- `--lang en` 输出英文评论。`--enforce` 让没有有效测试或弄坏测试的改动以退出码 1 结束。
- 门禁在临时副本里运行，不修改传入的两个目录。

## 缺测试时自动补一条

结论为 `no_tests` 或 `no_valid_test` 时，加上 Issue 文本和 `--generate`，由现有的生成流程写测试。

```bash
testagent --set llm.base_url=http://localhost:8080/v1 --set llm.model=qwen \
  gate --base /path/to/before --head /path/to/after --issue issue.md --generate --markdown comment.md
```

- **测试只依据 Issue 写。** 模型拿不到这次改动的 diff，避免测试照着实现写。只有测试被否决时，它才会看到应用真实修复后的测试输出。
- **真实改动就是判据。** 原版在看不到真实修复时让模型自写候选修复，这里直接换成被评审的改动，不再请求候选修复。测试在真实修复下仍失败时会被否决并重新设计。
- **生成结果要过同一道门禁。** 每条生成的测试都是非弱证据的 `valid` 才会出现在评论里，状态为 `added`。否则为 `rejected`，不给出补丁。
- 评论只附补丁，是否合入由开发者决定。启用 `--generate` 会把 Issue、源码片段和测试输出发给配置的模型端点。

## 接入 GitHub Actions

[regression-gate.yml](../.github/workflows/regression-gate.yml) 在带 `bug` 标签或标题以 `fix` 开头的 PR 上触发，检出改动前后的两个版本，运行门禁，把评论写进作业摘要。作业会执行 PR 里的测试，所以只给只读令牌，不带密钥。门禁程序从改动前的版本安装，PR 不能修改用来检查它的程序。它目前只做检查，没有启用 `--generate`。

## 真实仓库回放

要回答的问题是：已合并的修复里，有多少带了能证明修复的测试。[gate_history.py](../bench/gate_history.py) 沿主线的第一父提交，找标题带 fix 或 bug、并且改了测试之外 Python 文件的提交，把提交前后的代码各导出一份，交给门禁判定。全程不调用模型。

| 仓库 | 候选修复 | 带有效回归测试 | 带了测试但没测到 | 没带测试 | 不涉及可执行代码 |
|---|---:|---:|---:|---:|---:|
| more-itertools | 30 | 18 | 1 | 3 | 8 |
| click | 30 | 22 | 1 | 6 | 1 |
| 合计 | 60 | 40 | 2 | 9 | 9 |

两个仓库各取最近的 30 个候选，环境为 Python 3.13.18 和 pytest 9.2.0。逐条记录在 [gate_history.json](../bench/gate_history.json)，下面的命令只读取记录并重新汇总。

```bash
python bench/gate_history.py --summary bench/gate_history.json
```

**人工复核了 11 个没有有效测试的候选。**

| 提交 | 标题 | 复核结论 |
|---|---|---|
| more-itertools `e4d2a4a` | prevent _marker exposure to user predicates | 行为修复。PR 只把原有测试的谓词放宽成 `*args`，放宽后的测试在旧代码上也通过 |
| more-itertools `8917216` | fix batched IDE/help() docs | 行为修复，改的是运行时的 `__doc__`，没有测试 |
| click `c5cced7` | `open_url()` on Windows | 行为修复，Windows 专属，没有测试 |
| click `5f86603` | pager with multi-call binaries | 行为修复，没有测试 |
| click `737bfbd` | race in `StreamMixer` finalization | 行为修复。PR 只挪动了原有断言的位置，没有能稳定复现竞态的测试 |
| more-itertools `540255d` | Less aggressive fix for issue #1284 | 重写上一个修复，行为不变 |
| more-itertools `f747624` | Fix up operator imports | 整理导入 |
| click `00e592c` | Pre-8.5.0 release changelog and doc fixes | 文档和注释，另有一处类型注释改写 |
| click `73e1550` | Fix sentinel typing | 以类型标注为主，附带一处运行时判断 |
| click `af73ce4` | Fix compatibility with pyright | 类型标注 |
| click `fde47b4` | Fix issues previously type ignored | 类型检查清理，附带两处运行时小改动 |

- **缺口约一成。** 60 个候选里 9 个不涉及可执行代码，6 个经复核不是行为修复，剩下 45 个行为修复。其中 40 个带了有效回归测试，5 个没有，占 11%。
- **触发条件要用缺陷标签。** 门禁原始输出把 11 个标为没有有效测试，其中 6 个只是标题写着 fix，实际是类型标注、重构或发布整理。
- **这是下限。** 两个项目的评审都很严格，候选也只有 60 个。复核结论是人工判断，提交号都已列出，可以逐个核对。

回放还暴露了门禁的三个问题，都已修复并补了测试。

1. **子测试被误读。** 两个有效测试用了 `subTest`，pytest 9 把它们的父测试显示为通过，门禁因此判成"没测到"。现在解析 `SUBFAILED`，并检查退出码和逐条结果是否一致。
2. **文档字符串修复被报成没带测试。** 现在判为 `no_code_change`。
3. **缺陷本身抛出的 `AttributeError` 被标成弱证据。** 现在只有测试用到新增的名字时才算弱证据。

在自己的仓库上回放需要一个装好测试依赖的解释器。脚本会执行项目自己的测试，请在可丢弃的环境里运行。

```bash
python bench/gate_history.py --repo /path/to/clone --limit 30 --python /path/to/venv/bin/python --out runs/gate_history.json
```

## 修复已知时的 60 题

原版在 60 题上的成绩是 26/60，判据是模型自写的候选修复。`agent_knownfix` 把每题的真实修复作为判据交给 Agent，其余不变，对应"修复已经在 PR 里"的场景。

```bash
python bench/run.py --method agent_knownfix --split test --limit 60 --run agent_knownfix_test60
python bench/evaluate.py --run agent_knownfix_test60 --workers 2
python bench/report.py agent_knownfix_test60 agent_test60_final --ref agent_test60_final
```

这组实验还没有运行。它的结果属于"修复已知"的设定，不能当作 SWT-Bench 成绩，后者要求看不到修复。

### 自动启动模型

运行记录以前只保存请求里的模型名，查不到实际加载的是哪个文件。现在可以把模型写成档案，由脚本启动和停止。

```bash
cp configs/models.example.yaml configs/models.yaml      # 填上自己的路径，这个文件不进 git
python bench/match_model.py --reference agent_test60_final --scan ~ --name qwen
python bench/run.py --method agent_knownfix --split test --limit 60 --run agent_knownfix_test60 --serve
```

- **`--serve`** 启动档案对应的 llama-server，等它就绪后运行，结束时停掉。不写名字时用配置里 `default:` 指定的档案。启动命令、模型文件的路径、大小和指纹都写进 `runs/<名字>/config.json`，服务日志在同目录的 `llama-server.log`。
- **`match_model.py`** 依次启动每个模型，关掉缓存问流程的第一步问题，和旧运行保存的回答比对，找出哪个模型复现了旧运行。这一步不需要 Docker。`--scan` 扫描目录下的 `.gguf` 文件，`--name` 只保留路径里带某个词的文件，`--profiles` 只比对指定的档案。最后会打印把最佳匹配设为默认需要写进配置的内容。
- **模型名默认用档案名。** 缓存按模型名分开，所以两个模型不会共用缓存。只有确认是同一个模型、要复用旧运行的缓存时，才把 `alias` 设成旧运行用的名字。
- **只停自己启动的进程。** 要先停掉已有的服务来腾出显存，在档案里写 `before` 和 `after`，`after` 在失败时也会执行。
- **环境变量不参与配置。** `LLAMA_ARG_*` 和 `LLAMA_API_KEY` 不会传给启动的服务，记录下来的命令就是全部配置。

### GitHub 下载被限流

SWT-Bench 为了算出每道题的镜像名，每次启动都要从 GitHub 下载该项目的依赖文件。请求被限流时，整次运行会在第一题之前失败，报 `Could not find requirements.txt`。现在每个文件下载成功一次后保存在 `.cache/swt_raw`，之后的运行和评分不再为它联网。被拒绝的请求会自动重试几次。第一次仍然需要联网。

## 已验证与未验证

**已验证**

- `python -m pytest -q` 共 143 项通过，其中 28 项为门禁测试，1 项覆盖 `agent_knownfix`，9 项覆盖模型启动器，5 项覆盖 GitHub 下载缓存。门禁测试在 ToyShop 上用真实 pytest 执行，覆盖四种结论、参数化部分恢复、改坏未改动的测试、无法收集、弱证据、子测试、退出码不一致、不涉及可执行代码的改动、测试侧文件随测试带到旧代码、`src/` 布局。
- 生成环节用脚本化模型验证了三件事：不再请求候选修复，真实修复能否决错误预期并触发重新设计，过不了门禁的生成结果不会给出。
- 门禁在两个真实项目的 60 个已合并提交上跑通，结果见上一节。

**未验证**

- 没有用真实模型测过补测成功率，`agent_knownfix` 的 60 题实验也还没有运行。它在 Docker 里的路径没有测试覆盖，单元测试只覆盖了本地任务。
- 模型启动器只在一个模拟 llama-server 接口的替身程序上测试过，没有在真实的 llama-server 和 GPU 上运行过。
- GitHub 下载缓存只用替身的请求函数和替身的评测程序测试过，没有接真实的 SWT-Bench 运行过。
- 工作流文件只做过语法检查，没有在 GitHub 上实际运行。
- 只支持 pytest 和本地执行。Django 自带的测试运行器和 SWT-Bench 的 Docker 镜像还没有接入。
- 测试侧文件按路径识别（目录名为 `tests`、`test`、`testing`，或文件名以 `test_` 开头）。`django/test/` 这类放在同名目录里的框架源码会被误当成测试侧。
- 生成环节的环内校验只覆盖改动里的 Python 文件。最终门禁按两个真实目录判定，不受这一点影响。
- 被测项目如果是没有 `__init__.py` 的命名空间包，又同时安装在运行门禁的解释器里，两份代码会被合并导入，只存在于已安装那份里的模块在另一侧仍能导入。本仓库的 `testagent` 就是这种情况，在本仓库自己的 PR 上运行工作流时要留意。
- `valid` 只证明测试能区分修复前后，不证明断言写得好。评论里附了修复前的失败信息，供评审人确认。
