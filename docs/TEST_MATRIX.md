# 需求—测试映射

对应 `docs/PRD.md` v1.0。测试数量以最终 `uv run pytest -q` 输出为准；本表描述覆盖关系，
不把被 skip 的 POSIX chmod 用例算作已完成。

| 需求 | 覆盖测试 |
| --- | --- |
| 0.2 前置 `run_metadata` 缓存 | `tests/test_cache_runs.py`（命中/未命中、attempt 隔离、过期、读写失败降级、schema v3 重建）；`tests/test_runs.py`（原有 attempt/最新语义回归） |
| FR-1.1 / AC-1.1 / AC-1.2 | `tests/test_selection.py`；`tests/test_auto_commands.py::TestLastCommand`、`TestPrCommand`（当前 head SHA 过滤、最新失败选择） |
| FR-1.2 / AC-1.5 | `tests/test_auto_commands.py::TestPrCommand`；真实无失败 PR 分支记录在 `docs/VALIDATION.md` |
| FR-1.3 / FR-1.4 / AC-1.3 / AC-1.6 | `tests/test_selection.py`（三种失败结论、排序、多候选、无候选、当前 head 回调边界）；`TestPrCommand`/`TestLastCommand` 的候选 stderr、`--workflow` 过滤 |
| FR-1.5 / AC-1.4 | `tests/test_auto_commands.py` 无失败退出 0 + stderr 提示、无 traceback；错误退出 1 |
| FR-1.6 / FR-1.7 | `tests/test_auto_commands.py` 分析/输出选项传递、JSON stdout 纪律；`tests/test_gh_run_command.py` 输出互斥 |
| FR-2.1 / FR-2.2 / AC-2.1 | `tests/test_cache_patterns.py`（attempt 分别计数、run 数、首末时间、最新 run、排序、repo/workflow 过滤、TTL） |
| FR-2.3 / AC-2.4 | `tests/test_report_builder.py::TestScanRecentFailedRuns`（上限、缓存复用、partial 重试与排除、单 run 失败不丢成功结果、限流停止、stderr 进度）；`tests/test_insight_commands.py` `--scan` 参数传递 |
| FR-2.4 / AC-2.2 / AC-2.3 | `tests/test_cache_patterns.py` 空缓存/空窗口/零错误覆盖文案；`tests/test_insight_commands.py::TestPatternsCommand.test_pure_cache_mode_never_needs_token_or_client`（不解析 token、不建 client、合法 JSON、stdout 无进度） |
| FR-2.5 / AC-2.5 | `tests/test_comparison.py`（exact、similar、新增、已解决、类型隔离、去重、确定性、run 身份）；`tests/test_insight_commands.py::TestCompareCommand` |
| FR-2.6 | `tests/test_insight_commands.py` attempt 传入 metadata/jobs/cache；非法 attempt 在认证前拒绝 |
| FR-2.7 / AC-2.6 | `tests/test_insight_commands.py` JSON 结构与 stdout 解析、warnings 可见、错误退出；`tests/test_report_builder.py` compare 写缓存 |
| FR-2.8 | `tests/test_comparison.py` 使用现有指纹与相似度函数；`tests/test_cache_patterns.py` 使用指纹表 |
| FR-3.1 / AC-3.1 | `tests/test_offline.py` 文件与 stdin（`-`）输出一致性、CRLF、真实二进制输入 |
| FR-3.2 / FR-3.5 / AC-3.4 | `tests/test_offline.py` 编码/BOM、`--language`、错误行上限、ANSI/GHA 标记、2400+ 行 head+tail 截断；`tests/test_extractor.py`/`test_normalizer.py` 原有回归 |
| FR-3.3 / FR-3.4 / FR-3.7 / AC-3.2 / AC-3.3 | `tests/test_offline.py` 隔离测试（GitHubClient/resolve_token/get_connection 抛错仍成功）、JSON 仅离线字段 + 指纹、终端不出现 GitHub 章节 |
| FR-3.6 / AC-3.5 / AC-3.6 | `tests/test_offline.py` 解码失败/未知编码与语言/不可读文件/用法错误均退出 1，无错误日志退出 0；`TestLogUsageExitCodes` 覆盖缺失 PATH、非法参数值、未知选项 |
| AC-3.7 | `tests/test_offline.py` Python/Node/Go 真实 fixture 回归；`tests/test_new_languages.py` 四语言正反例 |
| FR-4.1 / FR-4.2 / AC-4.1 / AC-4.2 | `tests/test_markdown_renderer.py`（无 ANSI、六章节 + Data Gaps、警告、置信度、raw lines、Quick Actions、与终端对等）；`tests/test_gh_run_command.py` 与 `tests/test_markdown_renderer.py` 互斥用法错误 |
| FR-4.3 / AC-4.3 | `tests/test_action.py` 静态验证 composite/Step Summary/失败不掩盖/权限/不打印 token；临时仓库真实 run 52451457881 中 Action 与 Step Summary 校验步骤 success，完整章节与错误提取存在，原工作流仍 failure |
| FR-4.4 / AC-4.4 / AC-4.6 | `tests/test_comment.py` marker、首次 POST、重复 PATCH、分页、畸形响应、失败降级；`tests/test_gh_run_command.py`/`test_comment.py` 的 `--json + --comment` 与无 PR/失败仍输出报告；临时仓库 PR run 52451024107 连续两次调用日志为 created/updated，PR #1 仅 1 条标记评论 |
| FR-4.5 / AC-4.5 | `tests/test_comment.py` 403/网络失败返回 None + warning + 退出 0；`tests/test_auto_commands.py` 无失败提示不在 stdout 污染报告 |
| FR-4.6 / FR-4.7 | `README.md`、`README.zh-CN.md`、`EXAMPLES.md` 的权限/安全/Action 章节；Action 不打印 token、无提权步骤 |
| FR-5.1 / AC-5.1 / AC-5.6 | `tests/test_config.py` 路径、旧 token-only 兼容、token+模式、权限警告、解析错误、`resolve_token` 优先级 |
| FR-5.2 / FR-5.3 / AC-5.3 | `tests/test_config.py` 字段/类型/正则/枚举/捕获组/资源校验，逐条警告且只跳过该条；`tests/test_custom_patterns.py` 全字段、默认值、`fixed_lines`、`end_pattern`、`context_pattern`、`location_select` |
| FR-5.4 / AC-5.2 | `tests/test_custom_patterns.py` 追加、同语言同名覆盖（含 Node 同名双内置全部替换）、其他语言不受影响、幂等 apply 与 reset |
| FR-5.5 / AC-5.4 | `tests/test_config.py` 条数/长度/重复次数/危险嵌套量词校验；`tests/test_custom_patterns.py` 大日志安全耗时与 PRD 示例可复制 |
| FR-5.6 / AC-5.5 | `tests/test_new_languages.py` 四语言 fixture 正例、反例、显式/自动语言隔离与现有语言回归；`tests/test_extractor.py` 全量现有断言 |
| FR-5.7 / AC-5.7 | `README.md`/`README.zh-CN.md` 的 `[[patterns]]` 指南、TOML 单引号解释、安全限制；`EXAMPLES.md` 第 9 节 |
| NFR-1/2/3/4/5/6/7/8/11 | 确定性实现、现有测试回归、stdout JSON 测试、离线性测试、CRLF/Windows 测试、bounded scan/limit 测试、无 token 泄露与权限降级测试、`ruff`+`mypy`+`pytest`、业务逻辑位于 `report_builder`/`selection`/`offline`/`config` |
| NFR-9 | 原仓库只读冒烟 + 私有临时仓库真实端到端验证均记录在 `docs/VALIDATION.md`：失败日志提取、历史 exact 匹配、Step Summary 全章节校验、PR 评论 created→updated 后仅 1 条标记评论、原失败结论未掩盖。`@v0.4.0` 远端标签形式需发布后复核 |
| NFR-10 | `README.md`、`README.zh-CN.md`、`EXAMPLES.md`、`AGENTS.md`、CLI `--help`、`CHANGELOG.md` 同步更新 |
