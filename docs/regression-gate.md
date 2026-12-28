# TestAgent 回归测试门禁

[独立分支](https://github.com/MeijiaWu/test-agent/tree/exp/regression-gate) · [门禁实现](../src/testagent/gate.py) · [测试](../tests/test_gate.py) · [CI 工作流](../.github/workflows/regression-gate.yml)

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
- **弱证据**：修复前的失败来自缺少符号或夹具报错，而不是断言失败，标为 `weak`，需要人工确认。
- **没改动的测试**：同一文件里未改动的测试也会跑。它们前后都通过时不计入结论，被改坏时算 `regression`。

整体结论按下面的顺序取第一个成立的：

| 整体结论 | 条件 | `--enforce` |
|---|---|---|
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

## 已验证与未验证

**已验证**

- `python -m pytest -q` 共 122 项通过，其中 22 项为门禁新增。门禁测试在 ToyShop 上用真实 pytest 执行，覆盖四种结论、参数化部分恢复、改坏未改动的测试、无法收集、弱证据、测试侧文件随测试带到旧代码、`src/` 布局。
- 生成环节用脚本化模型验证了三件事：不再请求候选修复，真实修复能否决错误预期并触发重新设计，过不了门禁的生成结果不会给出。

**未验证**

- 没有在真实项目的 PR 上统计过"多少修复 PR 缺少有效回归测试"，也没有用真实模型测过补测成功率。
- 工作流文件只做过语法检查，没有在 GitHub 上实际运行。
- 只支持 pytest 和本地执行。Django 自带的测试运行器和 SWT-Bench 的 Docker 镜像还没有接入。
- 测试侧文件按路径识别（目录名为 `tests`、`test`、`testing`，或文件名以 `test_` 开头）。`django/test/` 这类放在同名目录里的框架源码会被误当成测试侧。
- 生成环节的环内校验只覆盖改动里的 Python 文件。最终门禁按两个真实目录判定，不受这一点影响。
- 被测项目如果是没有 `__init__.py` 的命名空间包，又同时安装在运行门禁的解释器里，两份代码会被合并导入，只存在于已安装那份里的模块在另一侧仍能导入。本仓库的 `testagent` 就是这种情况，在本仓库自己的 PR 上运行工作流时要留意。
- `valid` 只证明测试能区分修复前后，不证明断言写得好。评论里附了修复前的失败信息，供评审人确认。
