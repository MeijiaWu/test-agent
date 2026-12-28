# TestAgent v3 · 让模型主动查找可能漏掉的测试

[独立分支](https://github.com/MeijiaWu/test-agent/tree/exp/test-prioritization-v3) · [和 v2 对比](https://github.com/MeijiaWu/test-agent/compare/exp/test-prioritization-v2...exp/test-prioritization-v3) · [模型决策与逐例数据](../bench/priority_v3.json) · [评分脚本](../bench/score_priority_v3.py)

**5 个新 PR 中，每个 PR 先跑两条测试，v3 命中 5 条历史 CI 失败，v2 命中 4 条，独立 Codex 命中 6 条。** v3 比 v2 多发现一个有失败的 PR，与独立 Codex 同为 3/5。全部增益来自同一个 PR。实际项目可以先以旁路实验使用，保留全量 CI。

## 在自己的 PR 上使用

在 TestAgent 仓库根目录安装依赖。准备两个源码快照和合并后版本的 pytest 节点 ID。收集测试会运行目标仓库的代码，请在隔离的测试环境中完成。选测程序只读取源码和 ID。

```bash
python -m pip install -e '.[dev]'
BASE=/path/to/base
HEAD_DIR=/path/to/merge
(cd "$HEAD_DIR" && python -m pytest --collect-only -q) > nodes.txt &&
testagent --set llm.base_url=http://localhost:8080/v1 --set llm.model=qwen \
  prioritize --agent --base "$BASE" --head "$HEAD_DIR" --tests nodes.txt \
  --budget 2 > reviewed.json
```

用本地模型服务公布的模型名称替换 `qwen`。服务需兼容 Chat Completions。启用 `--agent` 会把部分差异、用例名、测试代码和检索词发给配置的模型端点，输出也可能含有源码。私有项目应核对端点和凭据，妥善保管输出。省略 `--agent` 走 v2 的纯静态路径。原版从 Issue 生成测试的入口保持原样。

- 按 `tests[].id` 的返回顺序运行。保留的 `score` 是静态得分，检索补入池外的测试可能没有得分。切勿按分数重新排序。
- `review.baseline` 给出相同预算下的 v2 结果。`review.actions` 包含搜索结果、所选 ID 和简短的风险描述。引用原文只能核对出处，无法保证判断正确。
- `review.status` 为 `keep` 表示模型保留原排序，`promote` 表示采用模型提名，`fallback` 表示模型异常或决策不合规，`skipped` 表示候选不足两条。`turns` 记录发起的模型轮数。`usage` 只记录收到回复的调用，服务端未返回用量时不能推算真实成本。
- 选测不会执行测试或裁定 PR 是否可以合并。`full_suite`、输入异常或证据不足时直接跑全套。即使首批通过，也要保留后续 CI。

## 模型做了哪些决策

[静态排序器](../src/testagent/priority.py) 保持 v2 权重，额外为 [选测 Agent](../src/testagent/priority_agent.py) 提供差异和带行号的源码。模型只看到最多 10 条初选测试，长测试截取首尾，生产代码差异总计最多 6,000 个字符。每轮最多生成 2,048 个 Token，SDK 超时参数上限为 60 秒，禁用回复缓存和自动重试。

1. 模型可保留原顺序，提名最多两条，或提出最多三个 3–64 字符的检索词。
2. 如果模型要求搜索，程序在能解析的已收集测试 ID 与函数体内查找字面子串，最多补四条测试。模型收到新证据后再决定一次。它不能提供路径、执行命令或直接创建测试 ID。
3. 程序检查编号、重复项、提名数量和对应源码行。通过校验的用例依次置顶，其余名额按静态顺序补齐。模型失联、越界或引用不符会退回原始计划。

**为何需要搜索。** 在 [pytest #15326](https://github.com/pytest-dev/pytest/pull/15326) 的历史合并快照里，`get_stderr_fileno` 被改名。v2 前十条全绿。模型从变更中提出旧名称作为检索词，找到一个仍在导入旧名称的测试，并把它排在首位。本地运行产生了和 CI 一致的 `ImportError`。只对 v2 前十条重新排序不可能找到它。

**为何仍会漏选。** 同一 PR 还改了插件钩子和 NumPy 比较方法。四个搜索结果中有三个来自同一个参数化测试族，模型没有看到其他四条实际失败。独立 Codex 找到了全部五条。下一轮可以单独比较按测试函数分散搜索结果与目前按 ID 排序，观察是否提高候选覆盖率，同时检查真正需要多个参数的 PR 有没有退步。应换一批 PR 验证。

## 同题比较

三种方法都选 10 个不重复的完整 pytest 节点，先比较每个 PR 前 2 条的失败 ID 命中总数。前 k 的分母为各 PR 作业所有失败 ID 之和，多个参数可能来自同一个根因。前两条最多选 10 个 ID，其中若干 PR 的失败数超过 2，理论上这组最多命中 8 条。最后一列按 PR 计数，同一个 PR 的多个失败只计一次。

| 5 个新 PR，共 13 条失败 | 前 1 条 | 前 2 条 | 前 5 条 | 前 10 条 | 前 2 条发现失败的 PR |
|---|---:|---:|---:|---:|---:|
| 静态 v2 | 2 | 4 | 5 | 5 | 2/5 |
| 混合 v3 | 3 | 5 | 6 | 6 | 3/5 |
| 独立 Codex | 3 | 6 | 10 | 10 | 3/5 |

下表中的名次来自 GitHub Actions 记录与预测 ID 的交集。空缺表示前十未命中。

| 历史作业 | 收集用例 | CI 失败 | v2 命中名次 | v3 命中名次 | Codex 命中名次 | v3 动作 |
|---|---:|---:|---|---|---|---|
| [#15474](https://github.com/pytest-dev/pytest/actions/runs/46064547859/job/140726760363) | 4,840 | 3 | 1、2 | 1、2 | 1、2 | 保留 |
| [#15059](https://github.com/pytest-dev/pytest/actions/runs/45849948162/job/140013860049) | 4,854 | 1 | — | — | — | 一个检索词过短，退回静态排序 |
| [#15407](https://github.com/pytest-dev/pytest/actions/runs/43936006727/job/133540852701) | 4,802 | 3 | 1–3 | 1–3 | 1–3 | 保留 |
| [#15326](https://github.com/pytest-dev/pytest/actions/runs/41496369554/job/125453437054) | 4,786 | 5 | — | 1 | 1–5 | 检索后提名 |
| [#15321](https://github.com/pytest-dev/pytest/actions/runs/41369941927/job/125038127907) | 4,783 | 1 | — | — | — | 重排，未命中 |

### 旧案例复查

上轮留出的 3 个 PR 现已用于分析。共 6 条失败，前两条 v2 命中 4 条，v3 和 Codex 均为 5 条。新模型决策在 [#15521](https://github.com/pytest-dev/pytest/actions/runs/46895505617/job/143511106452) 中把第 3 名提到第 1 名。测试通过当前行号加一预测警告位置，中间隔了一行空行，实际第 487 行，预期第 486 行。这个案例启发了 v3 设计，因此单独报告。另两个 PR #15516、#15497 保留了前两条。旧案例的 v2、Codex 排序和本地结果沿用 [v2 记录](priority-v2.md)。

### 方法和边界

- 在 pytest-dev/pytest 失败的 PR 工作流中，从 v2 最后一条作业向更早的记录查找，取随后五个不同且可取得历史合并提交、基线、Ubuntu Python 3.12 作业和可完整解析失败清单的 PR。测试数量来自本地收集。所有 PR 都已有 CI 失败。#15474 与旧样本有相近的子进程行为。
- 先固定新样本、评分规则、v2 排序和 v3 决策逻辑，保存预测后核对失败 ID。两组 Codex 使用彼此分开的既有会话，每组在同一会话内处理五个新 PR。通过指令限制访问，没有系统级隔离。未向参测会话提供日志、答案或对方预测。每个 PR 只采样一次。
- 独立 Codex 可读两份源码、节点列表并自行写静态分析脚本。v3 从相同输入提取上下文，把程序生成的消息交给另一 Codex 会话，将结构化回复送回程序执行。5 个 PR 共 6 轮，含一次回退。这个实验比较完整选测流程，两组模型可见上下文和工具预算不同。没有测量等额 Token、端到端延迟或本地 Qwen，也没有验证跨仓库效果。
- 三种方法的前十条均在本地 Python 3.12.16 跑过，按历史 CI 评分。#15474 三组都额外触发了一次子进程资源清理相关失败，未计入。其他四个 PR 的本地失败 ID 与入选的 GitHub 失败一致。没有触发上游 CI。不能用这些数字推断生成新测试、修复缺陷或节省完整 CI 时间的能力。

## 复核和在本地模型上重测

只看保存的结果时只需标准库。开头三行本地差异对应 #15474。

```bash
python3 bench/score_priority_v3.py
```

[逐例清单](../bench/priority_v3.json) 记录 `base`、`merge`、节点列表摘要、三组预测、原模型回复与实际失败。仓库没有附上游项目快照、模型权重或整套测试 ID。使用对应历史提交，在 `$INPUTS/<PR号>/` 下放入 `before/`、`after/` 和 `ids.json`。最后一个文件是合并版本收集的完整节点 ID 数组或以 ID 为键的对象。应使用相同插件、Python 和项目版本，历史临时合并提交可能失效。脚本会核对节点列表和 v2 排名。以下命令在安装本仓库依赖后运行。

```bash
# 重新计算静态排序，并重放已记录的模型回复
python3 bench/score_priority_v3.py --inputs "$INPUTS" --pr 15326

# 让当前配置的模型重新决策，汇总时查看 live 行和逐例 review.status
python3 bench/score_priority_v3.py --inputs "$INPUTS" --pr 15326 --live \
  --set llm.base_url=http://localhost:8080/v1 --set llm.model=qwen
```

去掉 `--pr 15326` 可同时评测清单里的八例。回放不会请求模型，无法测量真实推理开销。`--live` 会把源码片段发送到指定端点。输出含逐例状态和服务端返回的用量，回退的样本也纳入评分。

本轮在隔离副本中运行 `python -m pytest -q`，100 项通过，含 19 项新增测试。另有仓库外的 11 项 VerifyLab 与 7 项边界检查通过。全量单测请在干净副本中运行，原报告测试会清理 `runs/report.md`。
