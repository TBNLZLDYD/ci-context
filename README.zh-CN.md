# ci-context

[![CI](https://github.com/TBNLZLDYD/ci-context/actions/workflows/ci.yml/badge.svg)](https://github.com/TBNLZLDYD/ci-context/actions/workflows/ci.yml)
[![GitHub Marketplace](https://img.shields.io/badge/Marketplace-ci--context%20Failure%20Report-2F81F7)](https://github.com/marketplace/actions/ci-context-failure-report)
[![PyPI version](https://img.shields.io/pypi/v/ci-context)](https://pypi.org/project/ci-context/)
[![PyPI downloads](https://img.shields.io/pepy/dm/ci-context)](https://pepy.tech/project/ci-context)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.11+](https://img.shields.io/pypi/pyversions/ci-context)](https://pypi.org/project/ci-context/)

> 一条命令获取完整的 CI 失败上下文。

![输入一个失败的 run ID，输出六段诊断报告。](assets/ci-context-marketing.gif)

**ci-context** 是一个 Python CLI 工具。给定一个失败的 GitHub Actions run
ID，它会自动抓取并综合所有相关上下文——错误、commit diff、PR 评论、历史
模式——并整合成一份可读的失败诊断报告。从此告别花 10-30 分钟手动翻
日志、查 commits、找 PR 评论。

整条流水线**确定性、零 AI、本地优先**：基于正则的错误提取器 + 稳定的
指纹匹配器 + SQLite 缓存，让每次运行既快又可审计。

0.4.0 在现有链路上增加了自动入口（`gh last`、`gh pr`）、跨 run 趋势与比较
（`gh patterns`、`gh compare`）、完全离线的本地日志分析（`log`）、可分享报告
（`--markdown`、PR 评论、GitHub Action / Step Summary），以及可扩展错误模式
与 Rust、C#、Ruby、PHP 内置支持。

## 直接加进 workflow（无需安装）

最省事的方式是用仓库自带的 composite Action：不用装 Python、不走 PyPI、只读
权限，报告直接出现在失败 run 的 **Step Summary**。该 Action 已上架
[GitHub Marketplace](https://github.com/marketplace/actions/ci-context-failure-report)。
把它放进一个依赖失败 job 的独立 `report` job：

```yaml
on: [push, pull_request]

permissions:
  contents: read
  actions: read
  pull-requests: read

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: pytest -q              # 你现有的测试命令

  report:
    needs: test
    if: failure()
    runs-on: ubuntu-latest
    steps:
      - name: Analyze failed run
        uses: TBNLZLDYD/ci-context@v0.4.1
        with:
          run-id: ${{ github.run_id }}
          github-token: ${{ secrets.GITHUB_TOKEN }}
          repo: ${{ github.repository }}
```

`test` 失败后，`report` job 会把六段式 Markdown 报告（Run Overview、Extracted
Errors、Commit Context、PR Context、History Pattern、Quick Actions）追加到该
run 的 Step Summary。注意 `if: failure()` 必须放在 job 上，不要重复放到 step
上——新 job 里此前没有失败步骤，step 级条件会直接跳过。原始失败不会被掩盖；
Action 从自己的 checkout 运行 `ci-context`，action 引用和 CLI 版本始终一致。
完整示例见 [`examples/ci-context-report.yml`](examples/ci-context-report.yml)，
下文是 CLI 的完整用法。

## 快速开始

```bash
# 1. 安装（需要 Python 3.11+）
pip install ci-context
# 或者用隔离环境：
pipx install ci-context

# 2. 确保已执行 `gh auth login`，或通过 --token 传 token，
#    或写入配置文件（见下文「认证」一节）。

# 3. 分析一个失败的 run
ci-context gh run 12345 --repo owner/repo

# 4. 在带 GitHub remote 的 git 仓库内，可省略 --repo
cd your-repo
ci-context gh run 12345
```

整个工作流就是一条命令：把 run ID 变成一份六段式报告——Run Overview、
Extracted Errors、Commit Context、PR Context、History Pattern、Quick
Actions。若部分上下文没抓全，报告会在靠前位置增加 Data Gaps & Warnings
一段，而不是悄悄留空。

## 功能特性

- **认证** — `--token` 参数、配置文件、`gh auth login` 三选一，按优先级自动选取。
- **错误提取** — 基于正则的尾优先扫描，跨失败 job 去重，每条错误带置信度
  等级（high / medium / low）和来源 step，每 run 上限 10 条。任何失败 job
  的日志读不到时，报告会列出缺失的 job 和原因。
- **Commit 上下文** — 触发 SHA、commit message、作者、变更文件列表（含
  `+/-` 行数）。
- **PR 上下文** — 标题、编号、作者、状态、review 结论、最新 review 评论
  及正文摘要（仅 JSON 输出；仅在 run 由 `pull_request*` 触发时出现）。
- **历史模式匹配** — 将每条错误在最近 N 次同 workflow 的 run 中分类为
  `[exact]` / `[similar]` / `[new]`；`[similar]` 在相同错误类型内比较
  规范化消息，而不是比较哈希。也会展示失败率趋势和可选的 commit pattern 提示。
- **指纹缓存** — 复现性分析走 7 天 SQLite 缓存（`~/.cache/ci-context/history.db`）。
  只有完整扫描才命中缓存，读了一半的 run 会重试，缓存键包含 workflow attempt。
- **数据缺口提示** — job 日志不完整、PR/commit/历史抓取失败会在终端和 JSON
  里明说，不再被当成“没有这项数据”。
- **可靠性** — 自动指数退避重试、速率限制预检并给出友好错误、10 秒网络
  超时、超大日志截断（头尾窗口 + `... (skipped N lines) ...` 标记）。
- **两种输出格式** — Rich 彩色终端报告（默认）与符合 F6 schema 的 JSON（`--json`）。
- **一条命令自动入口** — `gh last` 选择仓库最近的失败 run；`gh pr <n>` 只分析
  PR 当前 head 上最近的失败 run，不回退到旧提交。
- **趋势与对比** — `gh patterns` 按指纹聚合完整缓存扫描（不带 `--scan` 时不联网），
  `gh compare` 输出新增、持续（exact / similar）与已解决。
- **离线分析** — `log <path>`（`-` 读 stdin）复用 normalizer/extractor，不需要
  token、不联网、不读写 GitHub 缓存；输出含每个错误的本地指纹。
- **可分享报告** — `gh run --markdown`、对关联 PR 幂等更新评论的 `--comment`，
  以及自动写入 `$GITHUB_STEP_SUMMARY` 的 composite Action。
- **可扩展模式** — 在 `config.toml` 写 `[[patterns]]` 追加或覆盖规则；内置
  Rust、C#、Ruby、PHP。非法规则逐条警告并跳过，危险正则结构在加载时拒绝。
- **run 元数据缓存** — 完成的 run 快照按 `(run_id, repo, attempt)` 缓存，
  7 天 TTL 内重复 `gh run` 可省去元数据 API 请求。

## 命令参考

### `ci-context gh run <run-id>`

分析单个 GitHub Actions run 并输出失败报告。

| 选项 | 短选项 | 默认值 | 描述 |
|------|--------|--------|------|
| `--repo` | `-r` | 从 `git remote` 推断 | 仓库标识，格式 `owner/repo`。 |
| `--attempt` | | 最新 | 要分析的 attempt 编号；结论和元数据都来自这一次。 |
| `--force` | | `false` | 分析非失败 run（成功、进行中、已取消等）。 |
| `--no-history` | | `false` | 跳过历史模式匹配。 |
| `--no-pr` | | `false` | 跳过 PR 上下文获取。 |
| `--max-history` | | `30` | 扫描的历史 run 数量。 |
| `--error-lines` | | `5` | 每个错误展示的原始日志行数（上限 5——提取器最多保留 5 行）。 |
| `--json` | `-j` | `false` | 输出符合 F6 schema 的 JSON。 |
| `--markdown` | | `false` | 输出完整纯文本 Markdown 报告（与 `--json` 互斥）。 |
| `--comment` | | `false` | 在本 run 关联 PR 上创建或更新 Markdown 报告评论。 |
| `--no-color` | | `false` | 禁用 ANSI 彩色输出。 |
| `--token` | | 配置文件 / `gh auth` | GitHub API token。 |

```bash
# 标准用法
ci-context gh run 12345 --repo owner/repo

# 输出 JSON 以便管道到 jq
ci-context gh run 12345 --repo owner/repo --json | jq '.errors'

# 跳过慢速的上下文获取
ci-context gh run 12345 --no-history --no-pr

# 检查还在跑着的 run
ci-context gh run 12345 --force

# 可分享 Markdown 与幂等 PR 评论
ci-context gh run 12345 --markdown > report.md
ci-context gh run 12345 --comment

# stdout 为 JSON，评论正文仍为 Markdown
ci-context gh run 12345 --json --comment
```

`--markdown` 与 `--json` 同时使用是 CLI 用法错误（退出码 2）。`--comment`
独立于 stdout：即使加 `--json`，评论内容仍是 Markdown 报告。需要
`pull-requests: write` 权限（经典 token 为 `repo` scope）。无关联 PR 或评论
API 失败时，stderr 给出警告、报告照常输出、退出码仍为 0。隐藏的 per-run
标记保证同一 run 重复执行只更新已有评论，不堆积新评论。

### `ci-context gh last`

分析当前仓库最近的失败 run（`failure`、`timed_out`、`startup_failure`），
最多回看最近 100 个 run。等价于找到 run 后执行 `gh run <id>`。

| 选项 | 默认值 | 描述 |
|------|--------|------|
| `--repo` / `-r` | 从 git remote 推断 | 仓库标识 `owner/repo`。 |
| `--workflow` | 所有 workflow | 只考虑该 workflow 文件（如 `ci.yml`）。 |
| `--no-history`、`--no-pr`、`--max-history` | 同 `gh run` | 分析上下文选项。 |
| `--error-lines`、`--json`、`--markdown`、`--no-color`、`--force`、`--token` | 同 `gh run` | 输出与认证选项。 |

多个失败候选时，默认分析最新一个，并在 **stderr** 列出其他候选的 run ID、
workflow 名称和 URL；不提供交互选择。窗口内没有失败时给出提示、退出码 0；
加 `--json` 时 stdout 是合法的 `{"status":"no_failed_run","message":"..."}`。

### `ci-context gh pr <number>`

解析 PR 当前 head SHA，只分析该 head 上最近的失败 run。选项与 `gh last`
相同（同样支持 `--workflow`）。当前 head 没有失败 run 时明确提示并退出 0，
**不会回退到旧提交**；PR 不存在、认证、限流或网络错误退出 1。

```bash
ci-context gh pr 123
ci-context gh pr 123 --workflow ci.yml --no-history
ci-context gh pr 123 --json
```

### `ci-context gh patterns`

聚合缓存中完整扫描的错误指纹。不带 `--scan` 时是**纯缓存只读视图**，不发起
任何网络请求、不解析 token。输出始终披露覆盖范围（完整缓存扫描数、缓存扫描
时间范围和错误时间范围）；空结果会解释原因并提示 `gh run` 或 `--scan`，
不会表述为“没有反复出现的错误”。

```bash
ci-context gh patterns
ci-context gh patterns --since 7d --json
ci-context gh patterns --scan                 # 先扫描最近 10 个失败 run
ci-context gh patterns --scan 20 --workflow ci.yml --since 14d
```

`--scan [N]`（N 默认 10，最大 100）复用有界历史扫描流程，优先使用 7 天内完整
缓存记录，否则扫描并写回。进度与失败警告走 stderr。部分失败的扫描只记为
`partial`，不参与聚合，下次重试。

每行包含错误类型与规范化消息、出现次数（同一 `(run_id, attempt)` 的同指纹
只计一次，不同 attempt 分别计）、涉及 run 数、首次/最近出现时间、最近 run ID
和指纹。排序为出现次数降序，其次最近出现时间降序。`--since` 支持 `7d`、`14d`
这样的天窗口；底层扫描仍受缓存 TTL 约束。

### `ci-context gh compare <runA> <runB>`

重新提取并比较两个 run 的错误，输出 **新增**（仅 B）、**持续**（A、B 都有）
和 **已解决**（仅 A）。指纹相同为 `exact`；同一 `error_type` 且规范化消息
相似度 >0.8 为 `similar`。默认比较各自最新 attempt，可用 `--attempt-a` /
`--attempt-b` 指定；扫描结果会完整/部分写回缓存。

```bash
ci-context gh compare 12345 12346
ci-context gh compare 12345 12346 --attempt-a 1 --attempt-b 2 --json
```

两个命令都接受 `--repo`、`--token`、`--json`、`--no-color`；stdout 只包含渲染
结果，进度和警告在 stderr。

### `ci-context gh recent`

展示当前仓库最近的失败 run。优先使用 `--repo` 指定仓库，否则从当前
`git remote` 推断。除列出失败 run 外，还会输出整体 vs. 近期失败率
以及趋势（`increasing` / `stable` / `decreasing`）。失败率只统计有明确
成功/失败结果的已完成 run；排队中、运行中、已取消、已跳过、neutral、
stale 和 action_required 的 run 不计入。

| 选项 | 短选项 | 默认值 | 描述 |
|------|--------|--------|------|
| `--repo` | `-r` | 从 `git remote` 推断 | 仓库标识，格式 `owner/repo`。 |
| `--limit` | | `10` | 展示的最近失败 run 数量。 |
| `--json` | `-j` | `false` | 输出 JSON。 |
| `--no-color` | | `false` | 禁用 ANSI 彩色输出。 |
| `--token` | | 配置文件 / `gh auth` | GitHub API token。 |

```bash
ci-context gh recent
ci-context gh recent --repo owner/repo --limit 20
```

### `ci-context gh repo <owner/repo>`

为指定仓库展示最近失败 run。输出与 `gh recent` 一致，只是把仓库作为
位置参数传入（而非从当前工作目录推断）。

| 选项 | 短选项 | 默认值 | 描述 |
|------|--------|--------|------|
| `--limit` | | `10` | 展示的最近失败 run 数量。 |
| `--json` | `-j` | `false` | 输出 JSON。 |
| `--no-color` | | `false` | 禁用 ANSI 彩色输出。 |
| `--token` | | 配置文件 / `gh auth` | GitHub API token。 |

```bash
ci-context gh repo owner/repo
ci-context gh repo owner/repo --limit 25 --json
```

### `ci-context log <path>`

用与 GitHub Actions 日志相同的 normalizer 和 extractor 分析本地日志文件；
`<path>` 为 `-` 时读 stdin。该命令**完全离线**：不联网、不需要 token、不读
写 GitHub 缓存；指纹本地计算并写入输出。终端和 JSON 都明确标识离线模式，
不出现 commit / PR / history / Quick Actions 等章节，也不填充假数据。

| 选项 | 默认值 | 描述 |
|------|--------|------|
| `--json` / `-j` | `false` | 仅离线字段的 JSON（`mode: "offline"`，含每个错误的指纹）。 |
| `--encoding` | `utf-8` | 输入编码；默认自动去除 UTF-8 BOM。 |
| `--language` | 所有已注册语言 | 限定提取语言，如 `python`、`node`、`go`、`rust`、`csharp`、`ruby`、`php`。 |
| `--error-lines` | `5` | 每个错误的原始日志行数（上限 5）。 |
| `--no-color` | `false` | 终端输出去除 ANSI。 |

```bash
ci-context log ./build.log
ci-context log ./build.log --language rust --json
cat build.log | ci-context log -
ci-context log ./latin1.log --encoding cp1252
```

解码失败、未知编码/语言、文件不可读退出 1，并给出可操作提示（不打印
traceback）。成功分析但没有匹配错误时退出 0 且明确提示。超过 2000 行或
10MB 的日志复用头尾窗口与跳过标记，不会因文件过大而失控。

### Markdown、PR 评论与 GitHub Action

`gh run --markdown` 把完整报告（含所有警告、置信度与 Quick Actions）渲染为
无 ANSI 的 Markdown，`--comment` 复用同一渲染器。仓库内的
[composite Action](action.yml) 可在工作流失败时自动运行并把报告写入 Step
Summary，完整示例见 [示例 workflow](examples/ci-context-report.yml)。

```yaml
permissions:
  contents: read
  actions: read
  pull-requests: read

jobs:
  report:
    needs: test
    if: failure()
    runs-on: ubuntu-latest
    steps:
      - name: Analyze failed run
        uses: TBNLZLDYD/ci-context@v0.4.1
        with:
          run-id: ${{ github.run_id }}
          github-token: ${{ secrets.GITHUB_TOKEN }}
          repo: ${{ github.repository }}
```

在独立的 `report` job 中不要在 Action step 上再写 `if: failure()`：失败条件
应放在带 `needs` 的 job 上，新 job 内此前没有失败步骤，step 级条件反而会跳过
报告。只有在同一 job 内紧跟可能失败的步骤时，step 级 `if: failure()` 才正确。

Action 只安装 `uv`，从 `GITHUB_ACTION_PATH` 运行检出的 CLI，只写
`$GITHUB_STEP_SUMMARY`，不需要 PyPI 发布，也只需要读取 actions / contents /
PR 的权限；它不会掩盖原始失败，分析失败时该步骤同样失败。Action 本身不发
评论；如需评论，另行执行 `gh run <id> --comment` 并给 token 最小化的
`pull-requests: write` 权限，切勿把 token 传到不可信参数或打印到日志。

### `ci-context cache …`

管理本地指纹 / run 元数据缓存。

| 命令 | 描述 |
|------|------|
| `cache clear` | 清空所有缓存表。 |
| `cache stats` | 展示行数、数据库大小、数据库路径。 |
| `cache purge` | 仅删除 TTL 过期行（超过 7 天的）。 |

```bash
ci-context cache stats
ci-context cache purge
ci-context cache clear
```

### 全局选项

| 选项 | 短选项 | 描述 |
|------|--------|------|
| `--version` | | 输出版本号并退出。 |
| `--verbose` | `-v` | 启用 `DEBUG` 级日志（错误时同时打印堆栈）。 |
| `--help` | `-h` | 显示任意命令的帮助。 |

## 认证

按以下优先级解析 token——首个命中即用。

1. **`--token` 参数** — `ci-context gh run 12345 --token ghp_xxx`
2. **配置文件**，路径二选一：
   - Linux / macOS：`$XDG_CONFIG_HOME/ci-context/config.toml` 或
     `~/.config/ci-context/config.toml`
   - Windows：`%APPDATA%\ci-context\config.toml`

   文件格式（TOML）：

   ```toml
   token = "ghp_xxxxxxxxxxxxxxxxxxxx"
   ```

3. **`gh auth token`** — 调用 GitHub CLI 自身的 token。要求本机已安装
   并认证过 `gh`。

若以上三种方式都拿不到 token，命令会以 `AuthError` 退出，错误信息会
列出所有尝试过的方法。

## 自定义错误模式

同一个 `config.toml` 支持 `[[patterns]]`。只含 `token` 的旧配置无需改动。
用户规则与内置规则按 `language` + `name` 合并：同语言同名覆盖内置规则，其余
追加。Rust、C#、Ruby、PHP 已内置，`log --language` 与自动提取无需配置即可用。

```toml
token = "ghp_xxxxxxxxxxxxxxxxxxxx"

[[patterns]]
name = "Internal build failure"
language = "internal"
start_pattern = '^BUILD FAILED:'
message_pattern = '^BUILD FAILED:\s*(.+)$'
location_pattern = 'at (.+?\.int):(\d+):(\d+)'
end_condition = "next_start"
```

正则推荐使用 TOML **单引号字面量字符串**（如上），这样 `\s`、`\d` 的反斜杠
不会被 TOML 转义；若用双引号，必须把每个反斜杠写成 `\\`。`message_pattern`
必须包含至少一个捕获组。PRD 示例中的三组 `location_pattern`（文件、行、列）
也可直接使用，报告会规范化为 `file:line`；同样支持 0/1/2 组。

字段：`name`、`language`、`start_pattern`、`message_pattern`，可选
`location_pattern`、`end_condition`（`blank_line` / `next_start` / `eof` /
`fixed_lines`，默认 `next_start`）、`block_size`（默认 1，用于
`fixed_lines`）、`end_pattern`、`context_pattern`、`location_select`
（`first`/`last`，默认 `first`）。

校验逐条进行、不阻断 CLI：缺失/类型错误字段、非法正则、非法枚举、
`message_pattern` 无捕获组、超过资源上限或危险正则都会给出带规则名与字段的
警告并只跳过该条，token 与其他规则继续工作。资源上限：用户规则最多 50 条、
单条正则最长 500 字符、有界重复次数最多 10000；`(a+)+`、`(a|aa)+` 这类
嵌套/歧义量词在加载时拒绝，以避免大日志上的灾难性回溯。详见
[EXAMPLES.md 的配置示例](EXAMPLES.md#9-custom-pattern-config--offline-rust-analysis)
（英文示例文档）。

## 报告结构

`ci-context gh run <id>` 组装一份 `FailureReport`，并以六段式（终端）或
单个 JSON 对象（`--json`）形式渲染。

| # | 段落 | 内容 |
|---|------|------|
| 1 | **Run Overview** | Run ID、workflow、结论、触发事件、head SHA、耗时、attempt、URL。 |
| 2 | **Extracted Errors** | 最多 10 条错误，含类型、消息、文件位置、置信度、来源 step 及几行原始日志作为上下文。 |
| 3 | **Commit Context** | 触发 commit 的 message、作者、时间戳、变更文件列表（含 `+/-` 行数）；涉及依赖变更时给警告标记。 |
| 4 | **PR Context** | 编号、标题、作者、状态、review 结论、最新 review 评论、正文摘要（仅 JSON）。仅在 `pull_request` / `pull_request_target` 触发的 run 中出现。 |
| 5 | **History Pattern** | 每条错误在最近 N 次 run 中的 `[exact]` / `[similar]` / `[new]` 分类；含整体 vs. 近期失败率与趋势。 |
| 6 | **Quick Actions** | 后续可直接粘贴的 `gh` / `git` 命令：查看完整日志、查看 commit、查看 PR、重跑失败 jobs。 |

通过 `--no-pr` 与 `--no-history` 按需跳过较慢的段落；通过
`--max-history` 调整历史窗口大小。

有内容缺失时，终端报告会在 Run Overview 后增加 **Data Gaps & Warnings**
一段。`--json` 用 `warnings`（`source`、`message`）和 `log_coverage`
（`total_jobs`、`fetched_jobs`、`failed_job_ids`）提供同样的信息；run 和
history 记录还新增了 `run.workflow_path`、`history.eligible_runs` 和
`history.recent_eligible_runs`。

`--attempt N` 会取第 N 次 attempt 自己的 run 信息和结论，不会退回到最新
attempt；不存在的 attempt 会明确报错。

## 系统要求

- **Python 3.11+**（用到 `tomllib`、`match` 语句与现代类型注解）。
- `gh ...` 命令需要能访问目标仓库的 **GitHub API token**（上述三种方式之一）
  和到 `api.github.com` 的网络；不带 `--scan` 的 `gh patterns` 与
  `ci-context log` 不需要两者。

网络说明：`GitHubClient` 存活期间会屏蔽环境变量和 Windows 注册表中的代理
设置。不要在同一个进程里同时创建多个 `GitHubClient`；关闭其中一个会把
进程级代理设置恢复给其余实例。

## 安装

### 从 PyPI

```bash
pip install ci-context
# 推荐使用隔离环境：
pipx install ci-context
```

### 从源码（开发）

项目使用 **uv** 管理依赖。

```bash
git clone https://github.com/TBNLZLDYD/ci-context
cd ci-context
uv sync --dev
uv run ci-context --version
```

运行测试：

```bash
uv run pytest
```

## 数据 & 缓存路径

| 资源 | Linux / macOS | Windows |
|------|---------------|---------|
| 缓存数据库 | `~/.cache/ci-context/history.db`（尊重 `$XDG_CACHE_HOME`） | `%LOCALAPPDATA%\ci-context\history.db` |
| 配置文件 | `~/.config/ci-context/config.toml`（尊重 `$XDG_CONFIG_HOME`） | `%APPDATA%\ci-context\config.toml` |
| 缓存 TTL | 7 天（懒过期） | 7 天（懒过期） |

缓存保存错误指纹、按 attempt 记录的扫描状态（是否完整、哪些 job 失败），
以及按 `(run_id, repo, attempt)` 索引的 run 元数据——不写原始日志，也不写
token。完成的 run 快照在 7 天 TTL 内复用，进行中的 run 不缓存。缓存结构升级
时会丢弃旧缓存表并重建。

## 许可证

MIT
