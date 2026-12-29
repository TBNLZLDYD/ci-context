# 验证记录（2026-12-29）

本记录区分**自动化验证**、**真实 GitHub 只读冒烟**和**临时私有测试仓库端到端验证**。
所有外部写入只发生在按用户要求新建的临时测试仓库，原 `ci-context` 仓库没有提交。

## 自动化质量门

- `uv run pytest -q`：**650 passed, 3 skipped**（3 个 skip 为平台条件用例：
  Windows 上不执行的 POSIX 权限/缓存行为测试）。
- `uv run ruff check .`：通过。
- `uv run mypy src/`：通过。
- `uv run pytest -q --cov=ci_context --cov-report=term`：覆盖率 **94%**。
- 当前仓库未创建任何 git 提交；提交只存在于下方临时私有仓库。

## 真实 GitHub 只读冒烟（原仓库）

环境：Windows、Python 3.12.16、已登录的 `gh`，目标仓库 `TBNLZLDYD/ci-context`。
本机 Python HTTP 客户端使用临时导出的系统根证书才能访问 `api.github.com`；token 未写入
本文件或仓库。

| 命令（均省略 token） | 结果 |
| --- | --- |
| `gh run 32689238470 --repo TBNLZLDYD/ci-context --no-history --no-pr --json` | 退出 0；识别 `failure` / attempt 1；commit 上下文成功；job 日志返回 HTTP 410（GitHub 已过期），报告输出 0 条错误 + `job_logs` 警告 + 覆盖 `0/1`，未崩溃、未伪造错误 |
| 同一真实 run 的 `--markdown` | 退出 0；stdout 含 Run Overview、Data Gaps & Warnings、完整章节与 Quick Actions；无 ANSI；HTTP 410 日志缺口以 0/1 覆盖和警告呈现 |
| `gh last` / `gh compare` / `gh patterns` 的真实只读分支 | 分别验证了真实失败选择、过期日志降级与纯缓存视图；PR #1/#2 当前 head 无失败时均明确不回退旧提交 |

## 临时私有测试仓库端到端验证

按用户追加要求，使用已安装的 `gh` 新建私有临时仓库：

- 仓库：<https://github.com/TBNLZLDYD/ci-context-e2e-20261229-1240>
- 验证用 PR：<https://github.com/TBNLZLDYD/ci-context-e2e-20261229-1240/pull/1>

原仓库未提交，因此无法引用尚未发布的 `TBNLZLDYD/ci-context@v0.4.0`。临时仓库把当前
工作树的 0.4.0 代码与 `action.yml` 复制到 `ci-context-action/`，workflow 通过
`uses: ./ci-context-action` 执行**同一份未提交的 Action 代码**。这验证了 Action 本身，
但不等于验证远端发布标签。

Workflow 行为：

1. `test` job 故意输出 Python Traceback 并以 1 退出；
2. `summary` job 仅在 test 失败后运行（`needs: test` + job 级 `if: failure()`），调用
   composite Action 把 Markdown 写入 `$GITHUB_STEP_SUMMARY`；随后在同一 job 内扫描
   runner 的 step-summary 文件，确认报告标题、全部章节、提取出的错误均存在且不包含 token；
3. PR 上额外的 `comment` job 用 `GITHUB_TOKEN`（`pull-requests: write`）连续执行两次
   `ci-context gh run <id> ... --force --no-history --no-pr --comment --json`，并校验两次
   stdout 都是合法 JSON、run id 正确且不包含 token。

关键结果：

| 验证项 | 证据 |
| --- | --- |
| 真实失败 workflow / Action / Step Summary | Push run [52451457881](https://github.com/TBNLZLDYD/ci-context-e2e-20261229-1240/actions/runs/52451457881)：整体 `failure`（原失败未被掩盖）；`test` failure；`summary` success，Action 步骤和 Step Summary 校验步骤均 success；`comment` 在非 PR 事件上 skipped |
| 真实 PR 评论幂等 upsert | PR run [52451024107](https://github.com/TBNLZLDYD/ci-context-e2e-20261229-1240/actions/runs/52451024107)：`test` failure、`summary` success、`comment` success、整体仍 `failure`。comment job 日志依次出现 `PR comment created on PR #1.` 与 `PR comment updated on PR #1.`；GitHub API 查询 PR #1 只有 **1 条**带 `<!-- ci-context:report:52451024107 -->` 标记的评论（id `8174575536`），正文 1266 字符，含六个报告章节与真实提取的 `Python Traceback` / `e2e forced failure` / `src/example.py:7` |
| 真实失败日志提取 | 对 PR run 52451024107 执行完整 `gh run ... --max-history 5 --json`：退出 0；错误为 `Python Traceback`、message `e2e forced failure`、location `src/example.py:7`、confidence `high`；日志覆盖 `1/1`；无警告 |
| 真实历史匹配 | 同一 run：`history.total_runs_analyzed=3`、`eligible_runs=3`、失败率 100%、trend `stable`，当前错误命中 `exact`（含 3 个历史 run，总 occurrence 4）；PR 上下文成功取得 PR #1 标题 |
| 真实 `gh last` / `gh pr` | 在临时仓库中 `gh last` 选中最新失败 run 52451024107，并在 stderr 列出其余候选；`gh pr 1` 解析当前 head `c766c8d6241d` 并选中同一 run；两者都成功提取错误 |
| 真实 `gh patterns --scan` | 初始完整历史扫描缓存 3 个 complete scan；`gh patterns --scan 5` 扫描当前 run 后输出 4 个 complete scan，出现次数 4、涉及 run 数 4、latest run 52451024107，进度与结果正确；纯缓存模式不联网 |
| 真实 `gh compare` | `gh compare 52450911833 52451024107 --json` 输出 `new=[]`、`resolved=[]`、`persisting=[exact, similarity=1.0, "e2e forced failure"]`，无警告 |
| 真实 GitHub API 降级（原仓库） | 过期日志 410 时仍退出 0 并给出 coverage/warning，不伪造错误；详见上节 |

临时仓库在第 1 次运行中暴露并帮助修正了一个文档/示例缺陷：独立 `report` job 已经带
job 级 `if: failure()` 时，再给 Action step 加 `if: failure()` 会因为该新 job 内此前没有
失败步骤而跳过 Action。已修正 `examples/ci-context-report.yml`、`action.yml` 使用说明、
README/EXAMPLES 和 `tests/test_action.py`，修正后的真实运行确认 Action 执行成功。

## 结论与保留项

- 自动化质量门全部通过；真实临时仓库中已验证失败日志提取、历史匹配、`gh last` / `gh pr` /
  `gh patterns` / `gh compare`、真实 composite Action 写入 Step Summary、真实 PR 评论
  created→updated 幂等更新，以及原失败结论未被掩盖。
- 唯一没有远程验证的是已发布标签形式的 `uses: TBNLZLDYD/ci-context@v0.4.0`：这需要先经
  用户同意提交、打标签并推送/发布；本次严格没有改动原仓库的历史。临时仓库执行的是同一
  工作树复制出的本地 composite action。
- 临时私有仓库目前保留供复核，可在确认后删除；没有向原仓库写入 PR 评论或提交。
