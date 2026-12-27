# TestAgent v2 选测改动与真实 PR 回放

2026 年 12 月 27 日 · [起点 v1](https://github.com/MeijiaWu/test-agent/tree/205f5ecdbc77b3e54544f32982a88b36c86e97b0) · [v2 分支](https://github.com/MeijiaWu/test-agent/tree/exp/test-prioritization-v2) · [完整差异](https://github.com/MeijiaWu/test-agent/compare/exp/test-prioritization-v1...exp/test-prioritization-v2)

**建议把 v2 用于优先运行第一批测试，保留全量 CI。** 最终留出的 3 个 PR 共 6 条失败，前 2 条预算下 v2 命中 4 条，独立 Codex 命中 5 条。预算放宽到 5 条时，v2 和 Codex 都命中 5 条。当前证据不足以支持 v2 在排序准确率上超过通用 Agent。

## 本次修改

| 提交和文件 | 观察到的问题 | 修改与代价 |
|---|---|---|
| [第一轮排序](https://github.com/MeijiaWu/test-agent/commit/d3258c9cd3bbc19f52468225bd608e84ca0338a6) · [priority.py](../src/testagent/priority.py) | 旧文案出现在说明或输入里就会加分。函数越长，碰到相同词语的机会越多。 | 从断言、警告或异常匹配、常用测试比较方法中提取预期字符串。跟踪简单的局部变量绑定。先汇总改动模块里的字符串再比较，减少跨文件移动带来的误报。按测试长度和预期数量降低重复计分。只解析一次内容未变的测试文件。 |
| [调用关系](https://github.com/MeijiaWu/test-agent/commit/4e2e40e78381a5dc83616df2761326fbaaa3b98c) · [impact.py](../src/testagent/impact.py) | 通过辅助函数调用被改代码的测试，正文可能完全没有相关标识符。 | 对比模块级函数的 Python 语法树，解析绝对导入和别名，用反向广度优先搜索找一条最短调用路径。共享程度按不同测试函数计数，参数化展开不重复加分。 |
| [嵌套测试日志](https://github.com/MeijiaWu/test-agent/commit/697c9ab20d29bc20ccb9842ea693436489f08ec9) · [sandbox.py](../src/testagent/sandbox.py) | 外层 pytest 捕获的输出可能包含几轮内层 pytest 摘要。 | 单次运行中只读最后一个明确的短摘要，保留没有摘要标题时的兼容路径。仍拒绝同一摘要中重复的测试 ID。合并多次执行的日志应先按运行拆开。 |
| [评测记录](https://github.com/MeijiaWu/test-agent/commit/dc5d84d358d72963c136dd777a9520c6a2cec69e) · [原始清单](../bench/priority_v2.json) · [评分程序](../bench/score_priority_v2.py) | 总分会掩盖开发样例、复盘后改进和新样本的差别。 | 逐 PR 保存 GitHub 作业、提交、预测顺序、本地实际失败和三轮耗时。按三组分别算分。 |

本次变更覆盖 `testagent prioritize` 和 pytest 日志解析。未更换模型，未重跑 SWT-Bench，未修改默认分支的执行规则。选测本身没有模型请求。生成测试、诊断根因和自动修复能力未在此实验中比较。

## 为什么要改

**Click #3924** 的旧断言要求一段警告明确写出版本号。实现改成只提未来版本。v1 将长说明文案和一些迁移到其他模块的文字也排在前面，两个实际失败排在第 5、8。v2 把实际检查旧文案的两个参数排到了第 1、2。

**pytest #15532** 的许多测试通过 `callequal` 调用 `callop`，再触达 `_pytest.assertion.pytest_assertrepr_compare`。实现读取了模拟对象没有的 `fullwidth` 属性。第一次排序的前 10 条只命中 1 条。看过故障后加入调用路径，前 10 条全部命中。这个 PR 一共有 67 条失败，仍有 57 条没有进入第一批。此项属于针对已知问题的改进。

**pytest #15497** 的本地输出包含 8 行以 FAILED 开头的文字。6 行来自测试内部启动的其他 pytest 运行。仅解析最外层摘要后，记录的两条失败和 GitHub 一致。

## 分组结果

每个 PR 最多选 10 个当前 pytest 节点。前 k 条命中数指每个 PR 取排名前 k 条，与对应 Linux Python 3.12 作业的完整失败 ID 求交集，再按组相加。分母为组内所有失败 ID，参数化用例分别计数。多条失败可能来自同一根因。

| 样本 | 方法 | 前 1 条 | 前 2 条 | 前 5 条 | 前 10 条 | 前 2 条至少报错一次的 PR |
|---|---|---:|---:|---:|---:|---:|
| 开发样例 · 6 条失败 | v1 | 2 | 3 | 5 | 6 | 3/4 |
| | v2 | 4 | 6 | 6 | 6 | 4/4 |
| | Codex | 4 | 6 | 6 | 6 | 4/4 |
| 故障复盘 · 72 条失败 | v1 | 3 | 4 | 4 | 5 | 3/4 |
| | 加入调用路径前 | 3 | 4 | 5 | 5 | 3/4 |
| | 最终 v2 | 4 | 6 | 9 | 14 | 4/4 |
| | Codex | 4 | 6 | 9 | 14 | 4/4 |
| 最终留出 · 6 条失败 | v1 | 2 | 4 | 4 | 5 | 2/3 |
| | 最终 v2 | 2 | 4 | 5 | 5 | 2/3 |
| | Codex | 3 | 5 | 5 | 5 | 3/3 |

### 每个 PR 的原始作业与失败排名

下表列出前 10 条中命中失败的名次。空缺的失败用例没有被选入。

| 分组 | GitHub Actions 作业 | CI 失败数 | v1 | v2 | Codex |
|---|---|---:|---|---|---|
| 开发 | [click #3924](https://github.com/pallets/click/actions/runs/48370253098/job/148540237416) | 2 | 5、8 | 1、2 | 1、2 |
| 开发 | [werkzeug #3357](https://github.com/pallets/werkzeug/actions/runs/51209072138/job/158170849045) | 1 | 1 | 1 | 1 |
| 开发 | [pytest #15683](https://github.com/pytest-dev/pytest/actions/runs/51011701092/job/157492880999) | 2 | 2、5 | 1、2 | 1、2 |
| 开发 | [pytest #15055](https://github.com/pytest-dev/pytest/actions/runs/51143810462/job/157946541992) | 1 | 1 | 1 | 1 |
| 复盘 | [pytest #15585](https://github.com/pytest-dev/pytest/actions/runs/48813704068/job/150083972284) | 2 | 1、2 | 1、2 | 1、2 |
| 复盘 | [pytest #15548](https://github.com/pytest-dev/pytest/actions/runs/47758269378/job/146426675432) | 2 | 1 | 1 | 1 |
| 复盘 | [pytest #15546](https://github.com/pytest-dev/pytest/actions/runs/47671051809/job/146150136025) | 1 | 1 | 1 | 1 |
| 复盘 | [pytest #15532](https://github.com/pytest-dev/pytest/actions/runs/47281420367/job/144867871504) | 67 | 10 | 1–10 | 1–10 |
| 留出 | [pytest #15521](https://github.com/pytest-dev/pytest/actions/runs/46895505617/job/143511106452) | 1 | 7 | 3 | 1 |
| 留出 | [pytest #15516](https://github.com/pytest-dev/pytest/actions/runs/46574865491/job/142394881682) | 3 | 1、2 | 1、2 | 1、2 |
| 留出 | [pytest #15497](https://github.com/pytest-dev/pytest/actions/runs/46246153648/job/141293748803) | 2 | 1、2 | 1、2 | 1、2 |

### 实验方法与限制

- **开发组**沿用 v1 的 4 个样例及独立 Codex 预测，开发者已知失败项。Click 提供旧版逐行覆盖，其他样例都未提供。
- **复盘组**从 pytest 项目失败的 PR 工作流中筛选出 Ubuntu Python 3.12 作业。要求能读取合并快照、完整失败节点及相符的失败总数。每个 PR 只取一个作业。先记录第一轮预测，揭晓失败后才开发调用关系功能。原始清单中的 `first_pass` 保留了当时的成绩。
- **最终留出组**在固定两个排序源文件后，沿 GitHub API 下一页按相同条件取前三个不同的可用 PR。对完答案后未再调整排序规则。3 个 PR 都来自 pytest，且 #15516 和复盘组 #15548 涉及相近的子进程行为。样本量小，不能外推到其他技术栈。
- 新增的 7 个 PR 每个都使用独立 Codex 上下文。双方获得相同的改动前后源码、当前测试 ID 和相同的覆盖信息。Codex 可自行写静态分析脚本。要求不运行项目、不查外部资料，不看其他目录。通过指令限制访问，没有操作系统级隔离。每个 PR 仅取一份 Codex 答案。
- 所有排名先按完整 ID 核对，随后在本地 Linux Python 3.12.16 下实跑选中清单。11 个 PR 中，v2 本地复现的失败 ID 与各自入选的历史失败 ID 相符。pytest 项目按 tox 设置 `PYTHONWARNDEFAULTENCODING=1`，否则 #15546 的编码警告无法在本地重现。v1 在 #15548、#15516 各出现一条本地额外失败，日志涉及子进程资源清理。评分仍按 GitHub 记录，具体差异由评分脚本输出。
- 全部样例都来自已知有失败的作业。没有统计正常 PR 的误报率、完整 CI 耗时、模型价格或自动修复成功率。

### 排序耗时

相同机器和输入交替运行 v1、v2，各执行 3 次独立 CLI 进程。先取每个 PR 的中位数，再对 11 个中位数取中位数，v1 为 **1.967 秒**，v2 为 **0.936 秒**。v2 避免重复解析内容相同的测试文件。Click 上 v2 较慢，单个项目会有波动。计时包含启动、读取输入和排序，未计入下载、测试收集、生成覆盖或 pytest 执行。没有等条件 Codex 计时。

## 如何复核

### 1. 在本分支根目录核对现有成绩

```bash
python3 bench/score_priority_v2.py
```

这条命令只需 Python 标准库，读取 [priority_v2.json](../bench/priority_v2.json)。前两行本地与 CI 的差异是保存的 v1 观测。程序不会重新下载仓库、执行目标测试或调用模型。

### 2. 复跑一次排序

选择数据文件中的一条记录，按 `base` 和 `merge` 取得改动前和 GitHub 当时的合并快照。PR 最新分支可能已经包含修复。下例以 pytest #15521 为例，假定这两个目录和对应 Python 依赖已经就绪。pytest 收集会执行项目代码，请在不含凭据的独立环境完成。

```bash
BASE=/path/to/base
HEAD_DIR=/path/to/merge
(cd "$HEAD_DIR" && python -m pytest --collect-only -q) > nodes.txt &&
PYTHONPATH=src python -m testagent.cli prioritize \
  --base "$BASE" --head "$HEAD_DIR" --tests nodes.txt --budget 10 > first.json
python3 bench/score_priority_v2.py --verify-case 'pytest-dev/pytest#15521' \
  --base "$BASE" --head "$HEAD_DIR" --tests nodes.txt
```

也可提供包含完整节点 ID 的 JSON 数组。复核程序先比较排序后的测试 ID 清单哈希，再核对十条预测及顺序。需要使用能加载相同快照、插件和版本的测试环境。Click 还需要旧版本逐测试覆盖数据，通过 `--coverage` 指定，格式见 [README](../README.md#prioritize-the-first-pytest-batch-for-a-pull-request)。仓库没有打包上游快照、完整 ID 清单和覆盖文件，GitHub 历史作业和临时合并提交可能过期。

### 3. 运行仓库测试

在干净的独立 checkout 安装 `python -m pip install -e '.[dev]'` 后运行。原仓库报告测试会清理 `runs/report.md`，请避开保存过真实实验结果的工作区。

```bash
python -m pytest -q tests/test_priority.py tests/test_priority_v2.py tests/test_nested_summary.py
python -m pytest -q
```

本次隔离副本全套 **81/81**。新增 14 项排序测试与 4 项日志解析测试。另在仓库外复跑既有 VerifyLab 11 项和边界检查 7 项，均通过。未触发新的云端 Actions。

## 读懂输出与使用边界

`tests[].signals.call_path` 从测试调用的第一个辅助函数开始，最后一项是改动的模块级函数。直接调用时只有一项。空数组表示没有解析到路径。 `helper_fanout` 是同一测试文件中，已收集的不同测试函数经选定最短路径共用最后一个辅助函数的数量。 `removed_phrases` 表示预期文本与消失的三词、四词片段的交集大小。三个字段都只用于优先级。

当前不完整支持动态派发、跨测试文件的辅助函数、相对导入、运行时参数生成和非 Python 测试。调用路径不会证明函数运行过。前几条通过只表示该批未观察到失败。排序失败、输入不完整或输出 `full_suite` 时应继续全量测试。
