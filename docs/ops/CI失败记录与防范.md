# CI/CD 失败记录与防范

> **状态**：现行｜编写日期 2026-12-11｜依据 `.github/workflows/ci.yml`、`docs/overview/门禁增量执行方案.md`
> **一句话**：每一次 CI 失败都要留下「运行链接 + 根因 + 修复 + 防复发」档案；同类问题第二次出现视为流程违规。
> **触发范围**：GitHub Actions 任一 job 变红（backend / web / mobile / subprojects / docs / scripts / plan），或本地 `bash scripts/ci/test.sh` 在 CI 上对应的门禁步骤失败。

---

## 1. 为什么要记

CI 失败按「单次事故」处理，修完就忘，结果同一个坑（平台路径、依赖漂移、扩展库 CPU 不兼容、时区）过几周换个形式再红一次，还要重新查一遍日志。本台账把失败固化成可检索的知识：

1. 后来者能直接从「报错原文 → 根因」定位，不用再翻 Actions 日志；
2. 修复时能对照历史案例判断是「新问题」还是「复发」；
3. 高频问题会被沉淀成 §4 的防复发清单和测试约束。

## 2. 记录规则（硬性）

1. **先修复、后记录、同批提交**：修复提交信息里写 `CI 记录: docs/ops/CI失败记录与防范.md §5 <条目名>`。
2. **每条必须字段齐全**：日期、运行链接（run 编号 + 失败 job/step）、关键报错原文、根因、修复（commit）、验证（新 run / 本地干净树复现）、防复发措施。
3. **复发必须留痕**：同类失败第二次出现，在已有条目末尾追加「复发记录（日期 + run 链接）」，并在 §4 补充防护；不允许只点 rerun / 重试通过就算解决。
4. **flaky 与基础设施问题也要记**：依赖下载失败、runner 抖动、GitHub 服务故障同样记一条，标注「基础设施/抖动」并说明是否需代码修复——否则真问题会被重复噪音淹没。
5. **只追加、不删除**：条目过时可标「已过时」，但保留根因供检索。
6. **记录不替代修复**：文档不是免修金牌；没有修复和验证的「记录」无效。

## 3. 排查步骤（照着做）

1. 打开失败 run → 进入红色 job → 展开失败 step，先看 `short test summary info` 附近**具体测试名/报错行**；不要只看 `Process completed with exit code 1`。
2. 需要原始日志时：run 页面右侧失败自动上传的 `pytest-log` artifact，或本地 `gh run view <run-id> --log-failed`（需已登录）。
3. 本地复现必须对着**失败 commit 的干净树**，避免工作区未提交改动污染结论：

   ```bash
   git worktree add --detach /tmp/ci-repro <失败 sha>
   cd /tmp/ci-repro/backend && TZ=UTC python -m pytest -q --tb=short
   # 用完清理（临时目录不入库、不残留）
   git worktree remove --force /tmp/ci-repro && git worktree prune
   ```

4. **本地 Windows 绿 ≠ CI ubuntu 绿**：平台相关资源（字体、盘符路径、二进制、系统服务）必须显式 mock 或跳过并注明原因；不能靠「我本机能跑」结案。
5. **文档漂移/路径类失败但本地通过**：用干净 clone（不是 worktree，clone 只含 tracked 文件）复现再改：

   ```bash
   git clone --quiet --branch master --single-branch . /tmp/ci-docs-repro
   cd /tmp/ci-docs-repro && python scripts/ci/check_docs_drift.py
   # 用完清理
   rm -rf /tmp/ci-docs-repro
   ```

   重点核对文档是否引用了 `.gitignore` 的本地私有文件/运行时文件——本机存在所以旧逻辑假绿，CI 干净 checkout 没有就会断链或路径不存在。

## 4. 高发问题速查（防复发清单）

| 类型 | 典型表现 | 正确做法 |
| --- | --- | --- |
| 测试依赖本机绝对路径 | `Can't open file "C:/Windows/..."`、`unknown url type: c` | 文件/字体/二进制一律用 `tmp_path` 临时文件 + mock 构造器，不读系统路径 |
| 依赖清单漂移 | `RuntimeError: Form data requires "python-multipart"` 之类导入期报错 | 依赖唯一真源是 `backend/requirements*.txt`，CI 按文件安装，禁止手写包名清单 |
| 扩展库 CPU 指令不兼容 | `SIGILL (exit 132)`，pytest 进程直接被杀 | 不在 CI 强装部分 CPU 不支持的 wheel（如 hnswlib）；用降级路径覆盖算法测试 |
| 外部服务/端口依赖 | 连接被拒、超时 | 单测 mock 外呼；需要真实服务的用例打 `integration` / `system` 标记，CI 不跑 |
| 时区/时间格式 | 断言差 8 小时 | 全程 UTC（`TZ=UTC`），API 时间串必须带 `Z`/`+00:00` |
| 换行/编码差异 | 文本 diff、读取失败 | 显式 `encoding="utf-8"`，换行归一化后再比较 |
| 文档引用被 gitignore 的本地私有文件 | 本机文档漂移绿、CI 报断链或路径不存在 | 私有文档只写《标题》纯文本、不建 `.md` 相对链接；检查器按干净 checkout 口径判断存在性；提交前用干净 clone 跑 `check_docs_drift.py` |
| 跨平台分支测试的平台盲区 | Windows 本机绿、CI ubuntu 报 `AttributeError: 'ManagedService' object has no attribute 'terminated'` | 跨平台逻辑用 `monkeypatch.setattr(mod.os, "name", ...)` 同时跑两条分支并断言 stop 前保存的对象（不要在宿主 OS 才走的分支里写错断言对象） |
| 跨平台路径/绝对路径语义差异 | Windows 本机绿、CI ubuntu 报 `assertion failed: parse_dirs(Some("C:/abs")).is_err()` | 路径安全判定不要只依赖宿主平台的 `Path::is_absolute()`；显式同时拒绝 Unix 根前缀（`/`、`\`）与 Windows 盘符（`C:`、`C:/`、`C:\`），测试覆盖两端写法 |
| 脚本依赖外部虚拟环境才有的包 | 后端 pytest 报 `ModuleNotFoundError: No module named 'requests'` | 外部 Spider_XHS venv 专属依赖（如 `requests`）延迟到真正下载时再 import；存在性判断/跳过路径不依赖后端未声明的包 |
| 仅本模块使用的常量/类型被 `export` | `前端新增死代码 2 条：src/utils/browseQuery.ts - BROWSE_SORT_VALUES / BrowseSort (used in module)` | 仅文件内部使用的常量/类型不要 `export`；新增导出前先想清楚消费者；提交前直接跑 `node scripts/ci/check-web-dead-code.mjs`（2026-12-21 提示词库类型导出再次复发） |
| 新增 `except` 只有 `pass`/`continue`/`return` | `test_logging_conventions.py` 报「静默吞掉异常」并指出 `file:line` | 预期降级分支必须 `logger.debug` 带分类说明与异常对象，非预期用 `logger.exception`；涉及 AI 校验/解析改动先跑 `tests/test_logging_conventions.py` |

## 5. 失败档案（按时间倒序，只追加）

### 2026-12-22｜run #50834916420｜rust：parse_dirs 未跨平台识别 Windows 盘符导致 Linux 测试失败

- **运行**：https://github.com/juemie233/ai-fashion-inspo/actions/runs/50834916420 ；失败 job：https://github.com/juemie233/ai-fashion-inspo/actions/runs/50834916420/job/156891707982 ；head `dcfecd2`。
- **失败 job/step**：`Rust sidecar（fmt / clippy / cargo test）` → `单元测试（cargo test --locked）`；其余 job（后端 / Web / 移动端 / 子项目 / 文档漂移 / 范围识别）均 success。
- **报错原文关键行**：`test tree_verify::tests::rejects_unsafe_dirs_and_excludes ... FAILED`；`thread ... panicked at src/tree_verify.rs:538:9: assertion failed: parse_dirs(Some("C:/abs")).is_err()`；`test result: FAILED. 9 passed; 1 failed`。
- **根因**：`tree_verify::normalize_relative` 只用 `Path::is_absolute()` 判绝对路径；Linux 上 `Path::new("C:/abs")` 被当作相对路径（`C:` 只是普通路径组件），而 Windows 本机识别为盘符绝对路径 → 同一安全用例 Windows 本地绿、CI ubuntu 红（平台路径语义差异）。
- **修复**：同批提交（含本条目，提交信息引用本节条目）：`normalize_relative` 显式拒绝 `/`、`\` 开头路径与 Windows 盘符前缀（`C:`、`C:/abs`、`C:\abs`、`C:relative`），补对应断言，合法相对路径不变。
- **验证**：本地使用项目约定的 D 盘 Rust 工具链（`RUSTUP_HOME=D:/tools/rustup`、`CARGO_HOME=D:/tools/cargo`）执行：`cargo fmt --check` 通过、`cargo clippy --all-targets --locked -- -D warnings` 通过、`cargo test --locked` 全部通过（10 单元 + 3 storage-audit 单元 + 66 集成 = 79 passed）；范围门禁第 14/15/16 项通过（执行 3/16，本地 Rust 检查已实际执行）；文档漂移通过（100 篇 / 876 路径 / 1122 端点）。
- **防复发**：见 §4 新增行——跨平台路径校验不能只靠宿主平台 `Path::is_absolute()`；显式处理盘符/根前缀并在单测中同时覆盖 `/abs`、`\abs`、`C:/abs`、`C:\abs`、`C:relative`。

### 2026-12-21｜本地门禁：移除 body_part 类别后移动端测试 tsc 失败

- **运行**：本地 `bash scripts/ci/test.sh`（分析详情标签展示修复批次；无远端 run 链接）。
- **失败 job/step**：第 13 项移动端（tsc + jest）；`mobile/__tests__/TagEditor.test.tsx(139,38) error TS2352`。
- **报错原文**：`Conversion of type '{ category: "body_part"; ... }[]' to type 'TagCategoryGroup[]' may be a mistake ... Type '"body_part"' is not comparable to type '"style" | ... | "free"'`。
- **根因**：`shared/types/inspiration.ts` 移除 `body_part` 类别后，`TagCategory` 联合类型不再包含该值；移动端 TagEditor 的 5000 标签性能用例仍用 `body_part` 作为测试分组。
- **修复**：移动端用例 fixture 改为合法类别 `attribute`（同批修复）。
- **验证**：`cd mobile && npx tsc --noEmit` 通过、`npx jest __tests__/TagEditor.test.tsx --runInBand` 11 例通过；修复后最终 `bash scripts/ci/test.sh --no-cache` 16/16 通过（后端 6015 passed、前端 309 文件/3036 条、移动端 863 条，后端覆盖率 93.93%）。
- **防复发**：改共享类别契约时同步 grep Web/Mobile 测试 fixture 与硬编码类别；提交前至少跑移动端 tsc，全量门禁会兜底。

### 2026-12-21｜本地门禁（并发/基础设施）：并行 pytest 擦除覆盖率数据导致 37.90% 假红

- **运行**：本地 `bash scripts/ci/test.sh`（分析详情标签展示修复批次；无远端 run 链接）。
- **失败 job/step**：第 1 项后端测试 + 覆盖率棘轮；`6011 passed`，但 `TOTAL 37.90% < 82.9%`。
- **根因**：同时段另一个会话正在执行 `bash scripts/ci/test.sh --staged --no-cache`，其 pytest 进程与本批门禁并发跑同一个 `backend/.coverage`，覆盖数据互相擦除；测试断言全部通过、此前同批次覆盖率正常，属并发/基础设施抖动，非本批代码回归。
- **修复**：无需代码修改；等待并发门禁结束后在无其他 pytest 的干净时段重跑门禁。
- **验证**：等待并发进程退出后重跑 `bash scripts/ci/test.sh --no-cache` 16/16 通过（后端 6015 passed，覆盖率 93.93%；前端 309 文件/3036 条；移动端 863 条）。
- **防复发**：全量门禁/pytest 不要与其他会话并行；本机门禁锁在 Windows 上可能误判陈旧锁，发现 `ps` 中有其他 pytest/门禁进程时先等其退出再启动。

### 2026-12-21｜本地门禁：分析详情弹窗未通过 Prettier 格式检查

- **运行**：本地 `bash scripts/ci/test.sh`（分析详情标签展示修复批次；无远端 run 链接）。
- **失败 job/step**：第 9 项前端格式检查；`scripts/ci/check-web-format.mjs`。
- **报错原文**：`[warn] web/src/components/model/AnalysisDetailModal.vue`、`[warn] Code style issues found in the above file. Run Prettier with --write to fix.`
- **根因**：新增 `AnalysisDetailModal.vue` 的模板/脚本改动手工换行后未跑 Prettier；提交前只跑了定向 vitest/eslint，未跑格式检查。
- **修复**：仅对该文件执行 `npx prettier --write src/components/model/AnalysisDetailModal.vue`，并复查换行为 LF（同批修复）。
- **验证**：`npx prettier --check src/components/model/AnalysisDetailModal.vue` 通过；修复后最终 `bash scripts/ci/test.sh --no-cache` 16/16 通过（后端 6015 passed，前端 309 文件/3036 条，移动端 863 条）。
- **防复发**：前端改动提交前统一执行 `npm run format:check`（或对本次改动文件运行 Prettier 检查），不仅依赖 eslint。

### 2026-12-21｜本地门禁：向量回填防循环重试 helper 新增静默 except

- **运行**：本地 `bash scripts/ci/test.sh`（向量回填循环修复批次；无远端 run 链接）。
- **失败 job/step**：第 1 项后端 pytest；`tests/test_logging_conventions.py::test_静默except必须分类记录`。
- **报错原文**：`以下 except 处理器静默吞掉异常（加 logger.debug 分类或 logger.exception）： - app/worker.py:915`。
- **根因**：`_retry_ollama_vector_backfills` 新增的 `_auto_retry_count` helper 捕获非法重试次数时仅 `except (TypeError, ValueError): return 0`，未按日志规范记分类日志；本批提交前只跑了定向测试，未跑 `test_logging_conventions.py`。
- **修复**：补 `logger.debug("向量回填自动重试次数非法，按 0 处理: %s", exc)`（同批修复）。
- **验证**：`pytest tests/test_logging_conventions.py -q` 通过；修复后最终 `bash scripts/ci/test.sh` 16/16 通过（后端 6007 passed，前端 309 文件/3033 条，移动端 863 条）。
- **防复发**：§4 已有「新增 except 只有 pass/continue/return」行；新增解析/重试 helper 的异常分支也必须带分类日志并传异常对象，提交前跑日志规范用例与默认门禁。

### 2026-12-21｜本地门禁：提示词库跨进程文件锁实现新增静默 except（并发提交 ea0c8f4）

- **运行**：本地 `bash scripts/ci/test.sh`（标签中文化批次；无远端 run 链接；失败代码来自并发会话已提交 `ea0c8f4`）。
- **失败 job/step**：第 1 项后端 pytest；`tests/test_logging_conventions.py::test_静默except必须分类记录`。
- **报错原文**：`以下 except 处理器静默吞掉异常（加 logger.debug 分类或 logger.exception）： - app/services/model_prompt.py:422 - app/services/model_prompt.py:437 - app/services/model_prompt.py:442`。
- **根因**：`ea0c8f4` 新增跨进程文件锁 `_try_acquire_file_lock` / `_release_file_lock` 时，三处 `except OSError` 只返回 `False`、`pass` 或静默关闭句柄，没有按日志规范记录；该提交未跑全量日志规范测试。
- **修复**：三处补 `logger.debug` 分类日志并传入异常对象（获取锁失败、释放锁失败、关闭句柄失败）；与标签中文化批次分开提交。
- **验证**：`pytest tests/test_logging_conventions.py -q` 通过；修复后最终 `bash scripts/ci/test.sh` 16/16 通过（后端 6002 passed，前端 309 文件/3033 条，移动端 863 条）。
- **防复发**：涉及锁、文件句柄、解析降级的新增 `except` 一律带 `logger.debug` 分类说明；提交前跑 `tests/test_logging_conventions.py`。并发会话的已提交代码也可能让本批门禁变红，失败日志先看失败文件是否属于本批改动。
- **复发记录**：2026-12-21「向量回填防循环重试 helper」再次触发同一日志规范用例（`app/worker.py:915`），见 §5 顶部条目；同一类问题连续第三次出现，提交前必须直接执行 `tests/test_logging_conventions.py`。

### 2026-12-21｜本地门禁：袜类验证置信度解析新增静默 except（并发提交 8efce2a）

- **运行**：本地 `bash scripts/ci/test.sh --no-cache`（提示词库批次；无远端 run 链接；失败代码来自并发会话已推送提交 `8efce2a`）。
- **失败 job/step**：第 1 项后端 pytest；`tests/test_logging_conventions.py::test_静默except必须分类记录`。
- **报错原文**：`以下 except 处理器静默吞掉异常（加 logger.debug 分类或 logger.exception）： - app/services/ai_service/sock_verify.py:241`。
- **根因**：`_parse_confidence` 解析非法字符串时 `except ValueError: return None`，只返回空值未记录降级日志；该分支由 `8efce2a` 新增，提交时未跑全量后端 pytest。
- **修复**：`except ValueError as exc:` 补 `logger.debug("袜类验证置信度无法解析，按缺失处理: %s", exc)`；与提示词库批次分开提交。
- **验证**：`pytest tests/test_logging_conventions.py tests/test_unit_sock_verify.py -q` 通过；修复后最终 `bash scripts/ci/test.sh` 16/16 通过（后端 5990 passed，前端 309 文件/3026 条，移动端 863 条）。
- **防复发**：新增「预期降级」的静默 `except` 必须带 `logger.debug` 分类日志并传异常对象；提交前跑 `tests/test_logging_conventions.py`；并发会话的已推送提交也可能是红灯来源，门禁失败先看失败文件是否属于本批改动。
- **复发记录**：2026-12-21「提示词库跨进程文件锁实现」再次触发同一日志规范用例（`model_prompt.py:422/437/442`，并发提交 `ea0c8f4`），见 §5 顶部条目；同一类问题反复出现，提交前应直接执行 `tests/test_logging_conventions.py`。

### 2026-12-21｜本地门禁：提示词库 API 仅内部使用的 3 个类型被 export 触发死代码基线

- **运行**：本地 `bash scripts/ci/test.sh`（提示词库批次；无远端 run 链接）。
- **失败 job/step**：第 11 项「前端死代码基线（ts-prune + Vue 组件引用）」。
- **报错原文**：`前端新增死代码 3 条：src/composables/useAiSettingsApi.ts - PromptCreateInput (used in module)`、`PromptListResult (used in module)`、`PromptUpdateInput (used in module)`。
- **根因**：提示词库 API 层把只在模块内部使用的请求/响应类型标记为 `export`，ts-prune 按无外部消费者记为新增死代码；与 2026-12-20 `browseQuery.ts` 条目同类。
- **修复**：去掉 `PromptCreateInput` / `PromptUpdateInput` / `PromptListResult` 的 `export`，保留 `PromptLibraryItem` / `PromptData` 等跨组件类型导出（行为与类型不变）。
- **验证**：`node scripts/ci/check-web-dead-code.mjs`、`check-web-unused-components.mjs`、`npx vue-tsc --noEmit`、相关 vitest 与最终 `bash scripts/ci/test.sh` 16/16 通过（前端 309 文件/3026 条）。
- **防复发**：新增 composable 类型先盘点跨文件消费者，只给外部使用的类型加 `export`；提交前直接跑第 11 项死代码基线。§4 已有同类行，本次为第二次复发。

### 2026-12-20｜本地门禁（干净 clone）：素材库审查提交遗留 browseQuery 未使用导出触发死代码基线

- **运行**：本地 `bash scripts/ci/test.sh --no-cache --files=<属性测试第四批 8 文件>`（干净 clone，HEAD `5a75729`，包含 `4090ec9`；无远端 run 链接）
- **失败 job/step**：第 11 项「前端死代码基线（ts-prune + Vue 组件引用）」。
- **报错原文**：`前端新增死代码 2 条：src/utils/browseQuery.ts - BROWSE_SORT_VALUES (used in module)`、`src/utils/browseQuery.ts - BrowseSort (used in module)`。
- **根因**：上一条素材库审查修复 `4090ec9` 在 `browseQuery.ts` 新增了 `BROWSE_SORT_VALUES` 与 `BrowseSort` 并 `export`，但两者只在模块内部（`normalizeBrowseSort`）使用；ts-prune 对仅本模块使用的导出报新增死代码。该提交在本地验证时未跑死代码基线，导致后续干净 clone 门禁被阻塞。
- **修复**：同批提交（含本条目，提交信息引用本节条目）：移除 `BROWSE_SORT_VALUES` 与 `BrowseSort` 的 `export`（仍保留模块内使用，行为/类型不变）。
- **验证**：`node scripts/ci/check-web-dead-code.mjs` 通过、Web 类型检查与后续范围门禁第 8~16 项通过。
- **防复发**：见 §4 新增行——仅本模块使用的常量/类型不要导出；新增导出前确认有跨文件消费者，提交前跑死代码基线。
- **复发记录**：2026-12-21「提示词库 API 内部类型多导出」再次触发第 11 项死代码基线（`useAiSettingsApi.ts` 的 `PromptCreateInput` / `PromptUpdateInput` / `PromptListResult`），见 §5 顶部条目；仅靠人工记忆不可靠，提交前应直接执行死代码检查脚本。

### 2026-12-20｜run #50564838291｜backend：Linux 平台盲区的 supervisor 测试断言 + 桥接脚本跳过分支提前 import requests

- **运行**：https://github.com/juemie233/ai-fashion-inspo/actions/runs/50564838291 （失败 job：https://github.com/juemie233/ai-fashion-inspo/actions/runs/50564838291/job/156023419270 ；head `020e1a4`）
- **失败 job/step**：backend 第 12 步「pytest 全量 + 覆盖率棘轮（≥82.9%）」；其余 job（mobile / web / docs-drift）均 success。
- **报错原文关键行**：
  - `FAILED tests/test_unit_script_audit_fixes.py::test_supervisor_stop_uses_process_tree_on_windows - AttributeError: 'ManagedService' object has no attribute 'terminated'`（`backend/tests/test_unit_script_audit_fixes.py:278`）
  - `FAILED tests/test_unit_spider_xhs.py::TestBridgeScript::test_unpack_api_result_and_download_skip_existing - ModuleNotFoundError: No module named 'requests'`（`backend/scripts/spider_xhs_bridge.py:451`）
- **根因**：
  1. supervisor 停止用例在 POSIX 分支断言 `svc.terminated`，但 `terminated` 是 `_FakeProc` 的字段且 `stop()` 后 `svc.proc` 已被置空；Windows 本机走 `os.name == "nt"` 的 taskkill 分支不会执行该断言，ubuntu 才暴露（平台盲区 + 断言对象写错）。
  2. `spider_xhs_bridge.py` 的 `_download_media_file` 先 `import requests` 再判断「目标已存在非空则跳过」；桥接脚本设计在外部 Spider_XHS 虚拟环境运行（有 requests），后端 CI 测试环境不装该包，测试覆盖的跳过路径也被导入错误打断。
- **修复**：同批提交（含本条目，提交信息引用本节条目）：
  - 用例同时用 `monkeypatch.context()` 切 `nt` / `posix` 两条分支，断言 stop 前保存的 `proc_win.waited` 与 `proc_posix.terminated/waited`（posix 分支不得调用 taskkill）；
  - `_download_media_file` 将「已存在非空目标直接返回」移到 `import requests` 之前（延迟导入）。
- **验证**：本地定向两用例及两测试文件通过；干净 clone 范围门禁 7/16 通过——后端全量 **5930 passed / 覆盖率 94.16%**、ruff / vulture / mypy、脚本规范（96 脚本 / 86 断言）、文档生成物一致、文档漂移（98 篇 / 832 路径 / 1105 端点）。
- **防复发**：见 §4 新增两行——跨平台分支测试用 `monkeypatch` 切 `os.name` 同时覆盖两条分支；外部 venv 专属依赖延迟导入，存在性/跳过路径不依赖未声明的后端包。

### 2026-12-20｜run #50564838291｜backend：余弦相似度对次正规数分量越界导致属性测试失败

- **运行**：https://github.com/juemie233/ai-fashion-inspo/actions/runs/50564838291 ；失败 job：`后端（lint / 迁移 / pytest 全量）`，失败 step：`pytest 全量 + 覆盖率棘轮（≥82.9%）`（第 12 步）；head `020e1a4`。后续 run #50565526253（head `8dd0c2a`）同一后端步骤再次失败。
- **报错用例与原文**（工件日志需登录下载；在失败提交同口径代码上用 Hypothesis 高例数压力复现）：`tests/test_property_vector.py::test_cosine_similarity_bounds_and_symmetry` 反例 `pair=([1.0], [1.8792520724502222e-160])`，`cosine_similarity` 返回 `1.000001007386092`，触发 `assert -1.0 - 1e-9 <= score <= 1.0 + 1e-9`。
- **根因**：`cosine_similarity` 用 `sum(x * x) ** 0.5` 求模；对次正规/极小分量（属性策略 `st.floats(-100, 100)` 会生成）平方下溢与 `**0.5` 舍入误差使模失真，导致点积/模乘积略大于 1。Windows 本机默认随机种子未命中，CI 种子命中；与平台无关但随 Hypothesis 随机样例暴露。
- **修复**：`backend/app/services/vector/similarity.py` 改用 `math.hypot` 求模，并先各自归一化再点积，最后将有限结果钳制在 `[-1, 1]`；`backend/tests/test_unit_vector_similarity.py` 增加次正规数回归用例。与本文档同批提交（`fix(vector): 修复余弦相似度在次正规数分量上的数值越界`）。
- **验证**：`python -m pytest tests/test_unit_vector_similarity.py tests/test_property_vector.py` 通过；对 5 个既有属性测试文件以 5000 例压力运行全部通过；余弦相似度 5000 例边界/对称性属性验证通过。
- **防复发**：数值型纯函数属性测试失败先按失败 commit 的输入用高例数复现（不要因本机默认种子绿就放行）；浮点向量计算使用 `math.hypot`/缩放或对结果做数学值域钳制，避免下溢/上溢破坏契约。

### 2026-12-19｜本地门禁：重构说明文档中的脚本路径缺少 backend/ 前缀

- **运行**：本地 `bash scripts/ci/test.sh --files="docs/features/后端领域重构实现说明.md,docs/文档索引.md" --no-cache`（无远端 run 链接）。
- **失败 job/step**：第 16 项「文档漂移（路径 / 端点 / 链接 / 索引 / 状态）」。
- **报错原文**：`docs/features/后端领域重构实现说明.md:52` 引用的 4 个脚本路径不存在（漏写 `backend/` 前缀，文件名含 douyin_parsing/xhs_api_parsing/xhs_note_parsing/run_scraper_helpers）。
- **根因**：文档写法漏了仓库内真实的 `backend/scripts/...` 路径前缀，门禁按真实文件校验失败。
- **修复**：将 4 处路径补为 `backend/scripts/...`。
- **验证**：修复后重新运行文档漂移检查。
- **防复发**：新增说明文档中的仓库路径统一写相对于仓库根的真实路径；提交前先跑 `check_docs_drift.py` 或默认裁剪门禁。
- **复发记录（同日）**：修复说明文档后，门禁又因本台账条目仍写旧脚本路径失败；已同步修正并复跑门禁。

### 2026-12-19｜本地门禁：API 参考文档生成物过期

- **运行**：本地 `bash scripts/ci/test.sh --files=<后端重构改动> --no-cache`（无远端 run 链接）。
- **失败 job/step**：第 15 项「文档生成物与代码一致（API / 数据模型 / 配置项）」。
- **报错原文**：`过期：docs\overview\API参考.md`；`请重跑：python scripts/data/gen_docs_from_code.py`。
- **根因**：后端重构调整了收藏中心/质量审核路由函数的文档字符串表述，生成物仍保留旧摘要。
- **修复**：执行 `python scripts/data/gen_docs_from_code.py` 重新生成 API 参考并纳入同一后端重构提交。
- **验证**：重新运行默认裁剪门禁，第 15 项通过（见后续门禁日志）。
- **防复发**：修改 router 的路径/方法/摘要后，先重跑 `gen_docs_from_code.py` 再跑门禁；提交前用生成器的 `--check` 确认无过期文件。

### 2026-12-19｜本地门禁（并发）：前端重构批次被并行移动端文档断链阻塞

- **运行**：本地 `bash scripts/ci/test.sh --files=<前端重构文件> --no-cache`（无远端 run 链接）。
- **失败 job/step**：第 16 项「文档漂移（路径 / 端点 / 链接 / 索引 / 状态）」。
- **报错原文**：`docs/mobile/移动端下一阶段规划-2026-12-19.md:121 mobile/app/scrape/xhs.tsx` 引用了不存在的文件。
- **根因**：并行会话正在推进移动端素材库/小红书采集页面，规划文档已落盘但对应页面文件尚未创建/未提交；本批仅修改 `web/src` 前端，未改动该文档或移动端文件。
- **修复/验证**：不修改并行会话文件；本批前端 `vue-tsc`、全量 vitest（289 文件 / 2880 条）、相关组件/页面定向测试与前端格式检查通过；待并行会话补齐移动端文件后复跑门禁。
- **防复发**：多会话并行时先检查 `git status` 与其他分支/未提交文件；门禁文档断链若指向并行 WIP，记录后交由对应会话收口，不跨域改文件。

### 2026-12-19｜本地门禁：小红书 Cookie 服务静默 except 触发日志规范失败

- **运行**：本地 `bash scripts/ci/test.sh --no-cache`（小红书 Cookie 一键获取功能批次，无远端 run 链接）。
- **失败 job/step**：第 1 项「后端测试 + 覆盖率」→ `tests/test_logging_conventions.py::test_静默except必须分类记录`。
- **报错原文**：`FAILED tests/test_logging_conventions.py::test_静默except必须分类记录`；新增 `app/services/scraper/xhs_cookie.py` 中 `_cookies_from_jar` 解析过期时间的 `except (TypeError, ValueError): pass` 未记录日志。
- **根因**：解析 `browser_cookie3` Cookie 过期时间时预期降级为忽略，但静默 `pass` 违反日志规范。
- **修复/验证**：改为 `logger.debug` 记录异常后忽略；`ruff`、`test_logging_conventions.py`、`test_unit_xhs_cookie_refresh.py` 通过，完整门禁复跑 `11/16` 通过（跳过移动端/子项目/文档生成因不涉及）。
- **防复发**：新增 except 必须按预期降级 `logger.debug` / 非预期 `logger.exception` 分类记录；提交前跑默认门禁。

### 2026-12-18｜本地门禁（并发/抖动）：vitest 覆盖率临时文件被并行进程删除

- **运行**：本地 `bash scripts/ci/test.sh`（小红书关注同步/排期审查修复批次，无远端 run 链接）。
- **失败 job/step**：第 9 项「前端测试（vitest + 覆盖率）」。
- **报错原文**：`Error: ENOENT: no such file or directory, open '...\\web\\coverage\\.tmp\\coverage-69.json'`；后端第 1-8 项、迁移链与类型等已通过。
- **根因**：并行会话同时运行前端 vitest/覆盖率，清空或覆盖了 `web/coverage/.tmp` 临时产物；本批前端测试本身未报断言失败。属并发/环境抖动，非代码缺陷。
- **修复/验证**：不修改代码；重跑同一门禁通过 `16/16`（后端、前端、迁移链、文档生成物与漂移全绿）。
- **防复发**：多会话避免同时跑全量前端覆盖率；门禁失败先看是否临时目录竞争，重跑后仍需确认全部步骤通过再提交。

### 2026-12-18｜本地门禁（并发）：并行会话 WIP 拉低 face_scan 覆盖率地板

- **运行**：本地 `bash scripts/ci/test.sh --no-cache`（小红书全量历史审查修复批次，无远端 run 链接）。
- **失败 job/step**：后端 pytest 关键模块覆盖率地板。
- **报错原文**：`[FAIL] app/services/task_runners/face_scan.py 88.02% < 94.0%`。
- **根因**：并行会话正在修改 face_scan/quality_check/vector 等模块，新增实现未带齐测试；本批小红书修复未涉及这些文件。后端全量测试本身 `5,538 passed`。
- **修复/验证**：不改并行会话文件；本批小红书/采集相关测试、ruff、脚本规范、文档生成物与漂移通过；待并行会话收口后重跑门禁。
- **防复发**：多会话并行时只处理/提交本批路径；若全量门禁被并行 WIP 阻断，记录具体未覆盖文件并由对应会话补测后再跑。

### 2026-12-18｜本地门禁（并发）：并行会话新增未使用导出触发前端死代码基线

- **运行**：本地 `bash scripts/ci/test.sh`（小红书博主全量历史批次，无远端 run 链接）。
- **失败 job/step**：第 11 项「前端死代码基线（ts-prune + Vue 组件引用）」。
- **报错原文**：前端新增死代码 3 条：`src/api/keyframes.ts - KeyframeTag`、`src/types/analysis.ts - VideoFrameSnapshot`、`src/types/analysis.ts - VideoFrameTag`。
- **根因**：并行会话正在开发视频帧级详情能力，新增类型尚未被消费；本批小红书全量历史改动未涉及这些文件。
- **修复/验证**：不改并行会话文件；本批后端全量 5,528 passed、前端 285 文件 / 2,859 条通过，文档生成物与漂移通过；待并行会话收口后重跑门禁。
- **防复发**：多会话并行时按路径只暂存/提交本批文件；新增导出前确认跨模块消费者或留到使用方同批提交。

### 2026-12-18｜本地门禁（环境）：本机真实库带 garment 分支迁移导致第 6 项无法定位版本

- **运行**：本地 `bash scripts/ci/test.sh --no-cache`（小红书博主自动采集批次，无远端 run 链接）。
- **失败 job/step**：第 6 项「库结构漂移（ORM ↔ 现有库）」。
- **报错原文**：`Can't locate revision identified by 'f2a3b4c5d6e7'`。
- **根因**：本机真实库仍带另一分支 garment 的迁移版本 `f2a3b4c5d6e7`，当前分支不包含该迁移；非本批迁移脚本问题（本批新增 `e6f7a8b9c0d1`，依赖当前 head `d5e6f7a8b9c0`）。
- **修复/验证**：不改真实库；用临时库 `ALEMBIC_DB_URL=sqlite:///<temp>` 执行 `alembic upgrade head` 后 `check_alembic_drift.py` 通过，再以同一临时库环境重跑门禁：后端 5,517 passed、前端 285 文件 / 2,858 条、ruff/脚本规范/文档生成物/漂移全部通过（14/16，跳过移动端与子项目）。
- **防复发**：切分支或多会话并行时，库结构漂移检查优先用 `ALEMBIC_DB_URL` 临时库；不要为了跑门禁回滚/修改真实库；提交信息引用本条目。

### 2026-12-18｜本地门禁：小红书采集审查修复的静默 except、只读连接与并行 WIP 用例

- **运行**：本地 `bash scripts/ci/test.sh --no-cache`（小红书采集审查修复批次，无远端 run 链接）。
- **失败 job/step**：
  1. 后端 pytest 日志规范用例：`FAILED tests/test_logging_conventions.py::test_静默except必须分类记录`，定位 `app/scrapers/xiaohongshu.py:48`；
  2. 脚本规范第 7 项：`backend/scripts/run_scraper.py:122 只读用途却以读写方式打开数据库`；
  3. 一次全量运行还遇到并行会话 WIP 用例 `tests/test_unit_ai_analyze.py::test_video_prompt_suffix_and_version_summary` 失败（期望 2 个视觉请求，实际出现新增嵌入请求），与小红书改动无关。
- **根因**：legacy 小红书风控门检读取页面文本失败时只有 `return`，未按约定补分类日志；加载已入库 token-free 源地址时用读写连接打开 SQLite；并行会话正在修改视频分析链路导致其测试瞬时失配。
- **修复**：legacy helper 内层 except 增加 `logger.debug`；`_load_existing_xhs_source_urls` 改为 `sqlite3.connect("file:<path>?mode=ro", uri=True)`；并行 WIP 用例不修改，等待其会话落盘后用相关测试与全量门禁复验。
- **验证**：`test_logging_conventions.py`、小红书/采集相关后端测试、`check_scripts.py`、`check_docs_drift.py`、`gen_docs_from_code.py --check` 均通过；前端 `type-check`、`lint`、全量 `npm test`（283 文件 / 2,852 条）通过；全量后端门禁复跑仍受并行视频分析 WIP 用例阻塞（见上第 3 点）。
- **防复发**：新增 except 分支按约定补 `logger.debug`/`logger.exception`；只读查询统一 `mode=ro` URI；多会话并行时先检查 `git status`/staged 文件，只暂存本批相关路径，并以相关测试 + 全量门禁最新结果为准。

### 2026-12-18｜本地门禁：f2 话题文档引用了不存在的脚本路径

- **运行**：本地 `bash scripts/ci/test.sh --files=<抖音话题写入改动文件> --no-cache`（使用临时迁移库，无远端 run 链接）。
- **失败 job/step**：第 16 项「文档漂移（路径 / 端点 / 链接 / 索引 / 状态）」。
- **报错原文**：文档漂移指出新文档引用了不存在的脚本路径（路径漏了 `backend/` 前缀）。
- **根因**：新文档写脚本路径时漏了目录前缀，实际文件为 `backend/scripts/scraper_download.py`。
- **修复**：改为真实仓库路径后复跑文档漂移检查。
- **验证**：第 16 项文档漂移通过；复跑默认裁剪门禁通过（见提交信息）。
- **防复发**：文档里的仓库路径按真实相对路径写全；新增文档后先跑 `python scripts/ci/check_docs_drift.py`。

### 2026-12-18｜本地门禁：f2 博主排期 composable 导出内部载荷类型触发死代码

- **运行**：本地 `bash scripts/ci/test.sh --files=<f2 按博主独立排期改动文件> --no-cache`（使用临时迁移库，无远端 run 链接）。
- **失败 job/step**：第 11 项「前端死代码基线（ts-prune + Vue 组件引用）」。
- **报错原文**：`前端新增死代码 2 条：src/composables/useF2AuthorSchedules.ts - F2AuthorScheduleCreatePayload / F2AuthorScheduleUpdatePayload (used in module)`。
- **根因**：两个载荷接口只在同文件函数签名内使用，却加了 `export`，被 ts-prune 记为未使用导出。
- **修复**：去掉 `export`，改为模块内 `interface`。
- **验证**：前端死代码基线通过；复跑默认裁剪门禁通过（见提交信息）。
- **防复发**：只在本模块使用的类型不要导出；新增导出前确认跨模块消费者。

### 2026-12-18｜本地门禁：f2 博主排期解析非法 schedule_id 静默 except

- **运行**：本地 `bash scripts/ci/test.sh --files=<f2 按博主独立排期改动文件> --no-cache`（使用临时迁移库，无远端 run 链接）。
- **失败 job/step**：后端 pytest 日常集。
- **报错原文**：`FAILED tests/test_logging_conventions.py::test_静默except必须分类记录`，定位 `app/services/scraper/f2_schedules.py:172`。
- **根因**：解析历史任务 `f2_schedule_ids` 时把非法 id 的 `except (TypeError, ValueError): continue` 写成静默降级，没有日志分类。
- **修复**：捕获异常并补 `logger.debug` 后继续，保持历史脏数据不阻断调度。
- **验证**：后端日志规范用例通过；复跑默认裁剪门禁通过（见提交信息）。
- **防复发**：新增服务的所有 `except` 至少写 `logger.debug`（预期降级）或 `logger.exception`；提交前跑全量 pytest。

### 2026-12-18｜本地门禁：Rust 存储深度校验新增静默 except 未记录日志

- **运行**：本地 `bash scripts/ci/test.sh --no-cache`（Rust 深度校验接入批次，无远端 run 链接）。
- **失败 job/step**：后端 pytest 日常集；`FAILED tests/test_logging_conventions.py::test_静默except必须分类记录`。
- **根因**：新增 `_safe_nonneg_int` 的非法数值转换 except 与 `_find_missing` 中 `stat()` 的 `OSError` 分支直接 `return 0` / `continue`，未记录分类日志。
- **修复**：两处改为 `except ... as exc` 并补 `logger.debug` 分类说明；复跑日志规范与相关测试通过。
- **验证**：后端全量 pytest（5414 passed）、覆盖率与关键模块地板、ruff/vulture/mypy、文档生成物/漂移、脚本规范均通过；`bash scripts/ci/test.sh --no-cache` 退出码 0。
- **防复发**：新增 except 分支按约定写 `logger.debug`/`logger.exception`；新模块/新 helper 开发完尽早跑全量后端 pytest（日志约定是 AST 静态扫描，只跑单个新测试发现不了）。

### 2026-12-18｜本地门禁（环境/并发）：并行会话合入 + 本机真实库跨分支迁移 + 仓库根 `CON`

- **运行**：本地 `bash scripts/ci/test.sh --no-cache`（Rust 深度校验批次，无远端 run 链接）。
- **失败现象**：
  1. 一次运行在 coverage 阶段报 `app/routers/generate.py 69.92% < 95.0%`（测试数 5403），随后确认并行会话正在把 Qwen4 图生图提交合入当前分支，测试收集与覆盖率在提交切换过程中不完整；
  2. 一次运行第 6 项「库结构漂移」报 `Can't locate revision identified by 'f2a3b4c5d6e7'`：本机真实库仍带另一分支 garment 的迁移版本，当前分支无该迁移；
  3. 仓库根两次出现未跟踪文件 `CON`（内容为 git 凭据提示），触发无法识别文件保守全量。
- **根因**：均为环境/并发原因，不是本批代码回归。
- **修复/验证**：等待并行提交落盘后重跑；不改动真实库，使用临时库（`ALEMBIC_DB_URL` + `alembic upgrade head`）运行第 6 项；删除 `CON` 残留。最终门禁退出码 0（7/16 项，按改动范围裁剪）。
- **防复发**：同一仓库多会话时避免同时改/提交；切分支后门禁第 6 项按临时库验证并保留真实库；不在仓库根产生 Windows 保留名文件，门禁失败先检查 `git status`。
- **复发（2026-12-18，Rust 门禁接入批次）**：全量门禁期间并行会话正在开发 f2 博主排期，未跟踪/未提交的 `app/services/scraper/f2_schedules.py` 出现静默 except 导致 `test_logging_conventions.py` 失败；属并行 WIP 而非本批改动，本批仅做针对性校验后单独提交，不暂存无关文件。

### 2026-12-18｜本地门禁：Qwen4 视觉接口新增导出类型触发死代码基线

- **运行**：本地 `bash scripts/ci/test.sh --files=<Qwen4 图生图接入文件> --no-cache`（无远端 run 链接）。
- **失败 job/step**：第 11 项「前端死代码基线（ts-prune + Vue 组件引用）」。
- **报错原文**：`前端新增死代码 1 条：src/api/generate.ts - VisionPromptPreview (used in module)`。
- **根因**：`VisionPromptPreview` 只在 `api/generate.ts` 内作为返回值类型使用，却用了 `export`，被 ts-prune 记为未使用导出。
- **修复**：去掉 `export`，改为模块内 `interface VisionPromptPreview`。
- **验证**：复跑默认裁剪门禁通过（见提交信息）。
- **防复发**：只在本模块使用的类型不要导出；新增导出前确认跨模块消费方，提交前跑默认裁剪门禁覆盖 ts-prune。

### 2026-12-18｜本地门禁：Qwen4 视觉服务静默 except 未记录日志

- **运行**：本地 `bash scripts/ci/test.sh --files=<Qwen4 图生图接入文件> --no-cache`（无远端 run 链接）。
- **失败 job/step**：后端 pytest 日常集。
- **报错原文**：`FAILED tests/test_logging_conventions.py::test_静默except必须分类记录`，定位 `backend/app/services/qwen4_vision.py:161`。
- **根因**：解析 llama-server 错误体时 `except Exception: return ...` 静默吞掉异常，不符合项目「预期降级至少 logger.debug 分类」约定。
- **修复**：捕获异常并补 `logger.debug("_error_detail: 忽略异常（预期降级）：%s", exc)` 后返回原文/状态码。
- **验证**：`tests/test_unit_qwen4_vision.py` 与日志规范用例通过；复跑默认裁剪门禁通过（见提交信息）。
- **防复发**：新增服务的 `except` 块不能只有 pass/return；预期降级写 `logger.debug`，非预期写 `logger.exception`，提交前跑全量后端 pytest。

### 2026-12-17｜本地门禁：试跑 custom_prompt 改为 Body 后 API 参考未刷新

- **运行**：本地 `bash scripts/ci/test.sh --files=<AI模型管理页审查修复文件> --no-cache`（无远端 run 链接）。
- **失败 job/step**：第 15 项「文档生成物与代码一致（API / 数据模型 / 配置项）」。
- **报错原文**：`过期：docs\overview\API参考.md` / `请重跑：python scripts/data/gen_docs_from_code.py`。
- **根因**：P2-10 将 `POST /api/ai/test-analyze` 的 `custom_prompt` 从 Query 改为 Form 请求体，并同步修改了 `quality-recheck` 的 docstring，生成式 API 参考文档没有刷新。
- **修复**：执行 `python scripts/data/gen_docs_from_code.py`，仅更新 `docs/overview/API参考.md` 中 `quality-recheck` 的一行描述；另两份生成物内容未变，归一化换行后未入库噪声。
- **验证**：复跑默认裁剪门禁通过：后端 5,387 passed、前端 279 文件/2,820 条、文档生成物一致、文档漂移通过，门禁执行 11/16（按改动范围跳过移动端/子项目）。
- **防复发**：修改路由参数位置、接口签名或 docstring 后，先跑 `python scripts/data/gen_docs_from_code.py` 再跑门禁；不要手工编辑生成文档。

### 2026-12-17｜本地门禁：AI 模型管理审查修复后模型删除测试替身缺 request

- **运行**：本地 `bash scripts/ci/test.sh --files=<AI模型管理页审查修复文件> --no-cache`（无远端 run 链接）。
- **失败 job/step**：后端 pytest。
- **报错原文**：`tests/test_unit_ai_models_router.py::test_delete_model_ok_and_404` 失败：`HTTPException: 500: 删除失败: '_FakeClient' object has no attribute 'request'`。
- **根因**：修复 P2-4 时发现 `delete_model` 使用 `httpx.AsyncClient.delete(..., json=...)` 在真实 httpx 下不支持 JSON 请求体（删除接口本身必然 500），改为 `AsyncClient.request("DELETE", ..., json=...)`；`test_unit_ai_models_router.py` 的 `_FakeClient` 只实现了 `delete()`，未同步实现 `request()`，导致全量门禁才暴露。
- **修复**：在测试替身 `_FakeClient` 中实现 `request(method, url, json=None)`，与真实 httpx 调用路径对齐；同时 `test_ai_models.py` 的 `FakeAsyncClient` 也补 `request`。
- **验证**：`tests/test_unit_ai_models_router.py::test_delete_model_ok_and_404`、`test_delete_model_refuses_active_model` 通过；修复后复跑默认裁剪门禁通过：后端 5,387 passed、前端 279 文件/2,820 条、文档生成物一致、文档漂移通过（11/16，按范围跳过移动端/子项目）。
- **防复发**：修改 HTTP 客户端调用方法（`delete`/`request` 等）时，同步更新所有测试替身的方法签名；删除模型等破坏性操作保留真实请求方法的集成/路由测试，避免替身掩盖 httpx 能力差异。

### 2026-12-17｜本地门禁：作品一键出图禁用按钮测试断言写法错误

- **运行**：本地 `bash scripts/ci/test.sh --files=<作品一键出图改动文件>`（无远端 run 链接）。
- **失败 job/step**：前端 vitest（第 9 步）。
- **报错原文**：`PersonItemsSection.works.test.ts > 作品里没有图片时禁用一键出图按钮`：`expected false to be true`。
- **根因**：测试用 `every((b) => b.attributes('disabled'))` 判断禁用；Arco 按钮的 `disabled` 属性值为空字符串（属性存在但字符串为假），不是组件真的未禁用。
- **修复**：改为判断 `b.attributes('disabled') !== undefined`，与项目其它 Arco 禁用按钮测试口径一致。
- **验证**：复跑门禁通过（后端 5,375 passed、前端 278 文件/2,814 条、ruff/mypy、文档生成物与漂移均通过；门禁按范围裁剪跳过移动端/子项目）。
- **防复发**：Arco `a-button` 的禁用态用 `attributes('disabled') !== undefined`（或 `.toBeDefined()`）断言，不能把属性字符串当布尔值。

### 2026-12-16｜本地门禁：抖音关注同步新增导出类型触发前端死代码基线

- **运行**：本地 `bash scripts/ci/test.sh --files=<抖音关注同步改动文件>`（无远端 run 链接）。
- **失败 job/step**：前端死代码基线（ts-prune）第 11 步。
- **报错原文**：`前端新增死代码 1 条：src/api/persons.ts - DouyinFollowSyncStart (used in module)`。
- **根因**：`DouyinFollowSyncStart` 只在 `persons.ts` 内部作为 `syncDouyinFollows` 返回值类型使用，却导出了；ts-prune 将其视为未使用导出。
- **修复**：移除 `export`，改为模块内 `interface DouyinFollowSyncStart`。
- **验证**：复跑门禁通过（后端 5,367 passed、前端 277 文件/2,803 条、移动端 77 个 suite/744 条、ruff/mypy、文档生成物与漂移均通过；门禁执行 14/16，按范围跳过子项目）。
- **防复发**：只在本模块内部使用的类型不要导出；新增导出前先确认跨模块消费方，提交前跑默认裁剪门禁覆盖 ts-prune。

### 2026-12-16｜本地门禁：抖音关注同步新增字段未刷新 API 契约 + 静默 except 无日志

- **运行**：本地 `bash scripts/ci/test.sh --files=<抖音关注同步改动文件>`（无远端 run 链接）。
- **失败 job/step**：后端 pytest。
- **报错原文**：
  - `tests/test_api_contract.py::test_api_contract_matches_snapshot`：`GET /api/bloggers/{blogger_id} 新增字段 ['douyin_follow_synced_at', 'douyin_followed']`；
  - `tests/test_logging_conventions.py::test_静默except必须分类记录`：`app/services/f2/following.py:121` 只有未分类的静默 except。
- **根因**：新增博主抖音关注字段后没有更新契约快照；新 f2 关注列表分页解析里 `total` 非整数时用了无日志的 `except ...: pass`，违反「静默 except 必须记录日志」约定。
- **修复**：用 `UPDATE_API_CONTRACT=1 python -m pytest tests/test_api_contract.py` 更新 `backend/tests/fixtures/api_contract.json`；在 `app/services/f2/following.py` 的解析 except 中补 `logger.debug`。
- **验证**：复跑门禁通过（后端 5,367 passed、前端 277 文件/2,803 条、移动端 77 个 suite/744 条、ruff/mypy、文档生成物与漂移均通过；门禁执行 14/16，按范围跳过子项目）。
- **防复发**：新增/变更响应字段必须同步更新 API 契约快照；新增 `except` 处理器必须写明预期降级日志或重新抛出，不能只 `pass`。

### 2026-12-16｜本地门禁：人物管理审查修复后前端 ViewSmoke mock 缺少 resetExtras

- **运行**：本地 `bash scripts/ci/test.sh --files=<47 个改动文件>`（人物管理代码审查修复批次；无远端 run 链接）。
- **失败 job/step**：前端 vitest（全量门禁内）；`src/views/__tests__/ViewSmoke.test.ts > 视图挂载冒烟 > PersonDetailView 加载态挂载不白屏`。
- **报错原文**：`TypeError: resetExtras is not a function`（`PersonDetailView.vue` 的 `watch` 调用新返回字段；视图测试 mock 未包含该字段）。
- **根因**：`usePersonDetailExtras` 新增 `resetExtras` 后，`ViewSmoke.test.ts` 对 composable 的完整 mock 没有同步添加新字段；定向 composable 测试全部通过，全量视图冒烟才暴露。
- **修复**：在 `web/src/views/__tests__/ViewSmoke.test.ts` 的 `usePersonDetailExtras` mock 中补 `resetExtras: vi.fn()`。
- **验证**：复跑门禁通过（后端 5,363 passed、前端 276 文件/2,798 条、后端 ruff/mypy、文档生成物与漂移均通过；门禁执行 11/16，按范围跳过 mobile/subprojects）。
- **防复发**：给 composable 增加返回字段时，用全仓库搜索同步所有视图级 mock；不能只跑新增/定向单测，提交前至少跑一次默认裁剪门禁。

### 2026-12-16｜本地门禁：博主详情改聚合接口后直接单测 mock 未同步

- **运行**：本地 `bash scripts/ci/test.sh --files=<本批改动>`（人物管理代码审查修复批次；无远端 run 链接）。
- **失败 job/step**：后端 pytest；`tests/test_unit_bloggers_router_admin.py::TestDetailEndpoints::test_get_blogger_merges_style_profile`。
- **报错原文**：`AttributeError: 'NoneType' object has no attribute 'execute'`（路由已改用 `inspiration_stats`，单测只 mock 了旧的 `count_inspirations`，且 `_to_dict` mock 仍只接受两个参数）。
- **根因**：为修复人物详情缺少 `last_inspiration_at`/评分聚合，路由契约从 `count_inspirations` 切换为 `inspiration_stats`；直接调用路由的单元测试没有随契约同步更新。
- **修复**：更新 `test_unit_bloggers_router_admin.py`，mock `inspiration_stats` 与新的 `_to_dict` 参数签名。
- **验证**：该用例通过；随后门禁复跑后端 5,363 passed。
- **防复发**：修改 service 方法签名/路由取数方式时，同步更新直接调用路由的 mock 与断言；把「详情聚合字段」纳入接口回归测试，提交前跑全量后端 pytest。

### 2026-12-16｜run #49799313728｜backend：文档漂移链接到 gitignore 的本地私有容量评估文档

- **运行**：https://github.com/juemie233/ai-fashion-inspo/actions/runs/49799313728 ；失败 job：`后端（lint / 迁移 / pytest 全量）`，失败 step：`文档漂移（手写文档引用的路径 / 端点）`（第 11 步）；head `0658892`。
- **报错原文关键行**（干净 clone 复现，与 CI 同口径）：`[FAIL] 文档检查未通过 2 处（路径断言 638 / 端点断言 1000；断链 2 / 未入索引 0 / 缺状态 0）`；两处断链：`docs/overview/项目情况说明.md -> ../archive/数据库容量评估.md`、`docs/文档索引.md -> archive/数据库容量评估.md`。
- **根因**：commit `74fe39f` 按「含真实数据统计，不公开」把归档目录的《数据库容量评估》（`docs/archive/` 下）从仓库移除并加入 `.gitignore`；但 `docs/overview/项目情况说明.md:149` 与 `docs/文档索引.md:134` 仍保留指向它的 markdown 相对链接。Windows 本机该 ignored 文件还在 → 旧检查器按 filesystem 判断存在、本地假绿；CI 干净 checkout 没有该文件 → 2 处断链。
- **修复**：同批提交（含本条目，提交信息引用本节条目）：两处改为纯文本引用（《数据库容量评估》，注明本地私有、gitignore 不入库；索引行改为无链接条目，不再承诺仓库内文件）；本地私有文档继续不入库。
- **防复发**：
  1. `scripts/ci/check_docs_drift.py` 的路径断言、相对链接、文档枚举改为「干净 checkout 口径」：`git ls-files` 跟踪且工作区未删 + 未跟踪但未被 `.gitignore` 排除；gitignore 的本地私有文件（含真实统计归档、运行时 DB）不再因本机存在而通过——本地与 CI 同口径。`backend/tests/test_unit_docs_drift.py` 新增用例覆盖「ignored 文档不参与扫描」「链接到 ignored 文件必报断链」。
  2. 私有/不公开文档只以《标题》文字提及，不建 `.md` 相对链接；索引里登记为纯文本行并写明不入库。
  3. 文档/路径类门禁失败且本地通过时，按 §3 第 5 步用干净 clone 复现后再提交。
- **验证**：本机 `python scripts/ci/check_docs_drift.py` 通过（82 篇文档 / 路径 638 / 端点 1000 / 断链 0 / 索引 89 篇）；干净 clone 同命令通过；`tests/test_unit_docs_drift.py` 12 passed；ruff 干净。
- **复发记录**：与 2026-12-13 run #49097918859「文档漂移把运行时数据库当成仓库文件」同属「本机存在但干净 checkout 不存在的 gitignored 文件」一类（见下方条目）；上次只对路径断言加了 allowlist，未改「本地 = 干净 checkout」口径，这次把检查器口径一并修掉。

### 2026-12-16｜本地全量 pytest：静默 except 未按规范记录（数据治理重复检测快路径）

- **运行**：`cd backend && python -m pytest -q`（精确重复扫描改用 `content_hash` 快路径后、提交前）。无远端 run 链接。
- **失败现象**：`tests/test_logging_conventions.py::test_静默except必须分类记录` 断言失败——新增的 `except OSError: continue` 跳过了缺失文件，但没有记录降级日志。
- **根因**：`build_hash_map_prefer_content_hash` 为保持「跳过不存在文件」口径新增了静默 `except`，遗漏项目日志规范（预期降级异常必须 `logger.debug` 带分类说明）。
- **修复**：改为 `except OSError as exc:` 并记录 `logger.debug("build_hash_map_prefer_content_hash: 忽略异常（预期降级）：%s", exc)`（同文件 `_digest` 既有口径）；提交与测试同批完成。
- **验证**：`test_logging_conventions.py::test_静默except必须分类记录` 与重复检测单测通过；`--files` 范围门禁 11/16 通过（后端 5328 passed、前端 275 文件/2781 条）。
- **防复发**：新增「预期降级」的静默 `except` 必须带上日志分类文案并跑 `test_logging_conventions.py`；不要为了快路径跳过项目级规范检查。

### 2026-12-16｜本地门禁：并发会话的 mobile 依赖缺失 + 仓库根 `CON` 触发保守全量

- **运行**：`bash scripts/ci/test.sh`（质量审核默认关闭 AI 生成检测批次）。无远端 run 链接。
- **失败现象**：门禁提示「检测到无法识别的文件，保守回退全量门禁：CON」；随后第 13 项移动端 jest 失败：`Cannot find module 'semver/functions/gte'`（`mobile/node_modules` 缺包）。后端 5325 passed、前端 275 文件/2780 条、ruff/vulture/mypy 等前置项均通过；失败发生在并发会话的 `mobile/` 改动与依赖，以及仓库根设备名 `CON`。
- **根因**：工作区同时存在另一会话的 `mobile/` 未提交改动与损坏的 `mobile/node_modules`（本批未触碰 mobile）；仓库根出现 Windows 设备名 `CON` 被门禁识别为未知文件，导致按改动范围裁剪失效、回退全量并卷入移动端。
- **处置**：不修改/不提交其它会话的 mobile 改动与 `CON`；以 `--files` 显式列出本批改动（后端配置/审核服务/测试、README、docs、ReviewPanel）重跑门禁验证本批改动；通过后再提交（提交不含 mobile 与 CON）。
- **防复发**：不在仓库根创建 Windows 保留设备名（`CON`/`NUL` 等）；门禁失败先看是否被并发会话/未知文件卷入侵入无关子项目，再按改动文件范围复验并在提交信息中注明。

### 2026-12-16｜本地全量 vitest + 门禁格式：参数调优重构批次

- **运行**：`cd web && npx vitest run`（全量自测）；`bash scripts/ci/test.sh`（本地门禁，第 12 项前端格式）。无远端 run 链接。
- **失败现象 1**：全量 vitest `SettingsPanel.test.ts > 模型配置页清除参数覆盖：刷新 overview + 当前模型 config，并清 dirty` 失败——`clearModelConfig` 未被调用。根因是新增「有未保存修改时禁用清除/复制」的防丢保护与既有「先改参数再清除覆盖」流程冲突；该流程本就会在确认后丢弃草稿，禁用会让用户无路可走。
  - **修复**：改为「允许操作，但在清除/复制确认文案中明确警告未保存修改将丢失」；模型配置页保留提示条；同步调整新增用例断言确认文案。
- **失败现象 2**：门禁第 12 项 Prettier 报 `web/src/components/model/SettingsModelsTab.vue` 未格式化（手工编辑后未跑 Prettier）。
  - **修复**：仅对该改动文件执行 `cd web && npx prettier --write src/components/model/SettingsModelsTab.vue`，`check-web-format.mjs --files` 通过；重跑门禁。
- **防复发**：手工改前端文件后先跑增量 `prettier --write <文件>` 再跑门禁；调整交互保护时先核对既有测试锁定的用户流程，防丢保护优先用“明确确认警告”而非直接禁用既有操作。

### 2026-12-15｜本地全量 pytest：apply_analysis 静默 except 被日志规范测试拦截

- **运行**：开发自测 `cd backend && python -m pytest -q`（组合分析结果推荐与批量应用功能批次；未产生远端 run 链接）。
- **失败 job/step**：`tests/test_logging_conventions.py::test_静默except必须分类记录`。首轮报错指向新增 `app/services/task_runners/apply_analysis.py:102/113` 两处 except 直接 return、未记录日志；复审修复轮又报 `app/services/ai_analysis_review.py:547` 的 `payload.batch_id` 解析 except 直接 return。
- **根因**：新增快照 JSON 解析、日志 id 解析与任务归属校验的容错分支只 return 空值/None/False，未按仓库约定 `logger.debug` 分类记录。
- **修复**：三处改为 `except ... as exc` 并补 `logger.debug` 分类说明；复跑日志规范与新增 apply/review 测试通过；随后全量后端 pytest、全量前端 vitest（2676 条）与 `bash scripts/ci/test.sh`（14/16，按范围跳过 browser-extension/face-service）均通过。
- **防复发**：新增 except 分支必须带分类日志（debug 忽略/exception 记录）；开发中尽早跑全量后端 pytest，不要只跑新增测试。

### 2026-12-15｜本地门禁：批量 AI 分析修复批次新增导出类型成死代码

- **运行**：本地 `bash scripts/ci/test.sh`（批量/组合分析审查修复批次，未产生远端 run 链接）。
- **失败 job/step**：第 11 项前端死代码基线；`前端新增死代码 1 条：src/api/tasks.ts - UnifiedTasksParams (used in module)`。
- **根因**：`fetchUnifiedTasks` 的查询参数类型 `UnifiedTasksParams` 只在 `tasks.ts` 内部使用，却被 `export`，被 ts-prune 记为无外部消费者的死导出。
- **修复**：去掉 `export`，保留模块内类型；重跑门禁通过（14/16，按改动范围跳过 browser-extension/face-service；后端、前端、移动端与文档生成物/漂移均通过）。
- **验证**：`bash scripts/ci/test.sh` 退出码 0；`npx vue-tsc --noEmit`、全量后端 pytest、全量前端 vitest 均通过。
- **防复发**：只在本模块使用的类型/常量不要 `export`；新增导出前先确认跨文件消费者，或直接由门禁的 ts-prune 基线拦截。`scripts/ci/tsprune-baseline.txt` 基线只减不增，不为新代码加豁免。
- **同类瞬时失败**：同批次另一次门禁运行中，另一会话正在写入 `web/src/composables/useModelFaceRegister.ts` 与其 race 测试，导致该测试瞬时 5 例失败；待写入落盘后定点与全量重跑均通过，非本批代码回归，按「并发会话文件写入中」记录。

### 2026-12-15｜本地门禁：人脸注册上传属性改动未过 Prettier

- **运行**：本地 `bash scripts/ci/test.sh`（人脸审查修复批次，未产生远端 run 链接）。
- **失败 job/step**：前端格式检查；`[warn] web/src/components/person/detail/PersonBloggerFaceRegister.vue` / `[fail] 上面列出的文件未按 prettier 格式化`。
- **根因**：为修复「上传选图自动 POST」新增 `:auto-upload="false"` 后漏跑该文件 Prettier；类型检查与单测均通过，仅格式门禁拦截。
- **修复**：对该文件执行 `npx prettier --write`；重跑门禁 15/16 通过（含后端 pytest/前端 vitest/face-service 存储测试/文档生成与漂移）。
- **防复发**：前端改动提交前对本次改动文件逐个跑 Prettier（或依赖 lint-staged），不能只看 `vue-tsc`/vitest 结果。

### 2026-12-13｜run #49097918859｜backend：文档漂移把运行时数据库当成仓库文件

- **运行**：https://github.com/juemie233/ai-fashion-inspo/actions/runs/49097918859 ；失败 job：`后端（lint / 迁移 / pytest 全量）`，失败 step：`文档漂移（手写文档引用的路径 / 端点）`（第 11 步）。
- **报错原文关键行**：`[FAIL] 文档与代码不一致 19 处（路径 693 条断言 / 端点 960 条断言）`；缺失均为 `README.md`、`docs/features/*`、`docs/ops/*`、`docs/overview/*` 引用的 `backend/fashion_inspo.db`、`face-service/face_service.db`、`backend/prompt_configs.json`、`backend/prompt_versions.json`。
- **根因**：这些是运行时 SQLite/提示词文件，已被 `.gitignore` 排除；本机工作区存在所以本地漂移检查通过，CI 的干净 checkout 不存在，文档里的路径断言因此失败。不是代码/端点错误，是检查器把「运行时文件」误当成「应入库的仓库文件」。
- **修复**：在 `scripts/ci/docs_drift_allowlist.txt` 增加 4 条 path 豁免，说明运行时文件不入库；不改历史文档中的部署路径。
- **验证**：clean checkout 等价工作区执行 `python scripts/ci/check_docs_drift.py` 通过；本次提交后重跑 CI。
- **防复发**：文档引用 `.db` / 运行时 JSON 等本地产物时，先判断是否 `git ls-files` 跟踪；未跟踪的加入 allowlist 并写原因，不把本机文件存在当作 CI 可通过的证据。
- **复发记录**：2026-12-16 run #49799313728 再次因 gitignore 的本地私有文档（归档目录的《数据库容量评估》）被文档链接而失败，见 §5 顶部条目；本次已把检查器改为干净 checkout 口径，并移除对私有文档的链接。

### 2026-12-13｜本地门禁：Vite 临时目录 rename UNKNOWN（基础设施抖动）

- **运行**：本地 `bash scripts/ci/test.sh`（门禁第 1 次，未产生远端 run 链接）。
- **失败 job/step**：前端 vitest 阶段；8 个测试文件导入失败，典型错误：`Error: UNKNOWN: unknown error, rename 'C:\Users\...\Temp\...\client\.tmp-...' -> '...\client\...'`。
- **根因**：Windows 临时目录下 Vite 缓存文件被并发/占用导致 rename 失败，属于基础设施抖动；同代码紧接着重跑门禁 11/16 全部通过，失败测试并非断言失败。
- **修复**：无代码修复；清理/重试后验证。本次功能提交沿用重跑通过的结论。
- **防复发**：门禁失败先区分断言失败与测试运行器/临时目录错误；遇到 `UNKNOWN: rename` 时清空测试临时目录/重跑，不修改业务代码掩盖；若在 CI runner 重复出现，再升级为缓存目录固定或串行执行。

### 2026-12-11｜run #573（48773999125）｜backend：PDF 字体回退用例在 Linux 读 Windows 字体

- **运行**：https://github.com/juemie233/ai-fashion-inspo/actions/runs/48773999125 ；同类失败还出现于 run 572、574。
- **失败 job/step**：backend「pytest 全量 + 覆盖率棘轮」；`FAILED tests/test_unit_collection_export_edges.py::test_register_pdf_font_candidate_load_error_falls_back`。
- **报错原文关键行**：`reportlab.pdfbase.ttfonts.TTFError: Can't open file "C:/Windows/Fonts/simhei.ttf"`、`urllib.error.URLError: <urlopen error unknown url type: c>`。
- **根因**：用例只 mock 了 `Path.is_file=True` 和 `pdfmetrics.registerFont`，没有 mock `TTFont` 构造。Windows 本机该字体真实存在所以本地绿；ubuntu 上 `TTFont` 真去读 `C:/...` 直接抛错，测试在「候选加载」阶段就挂了，回退分支根本没走到。
- **修复**：commit `16302d0`，改成 `tmp_path` 假字体 + mock `svc.TTFont` 抛 `OSError`，稳定覆盖「候选失败 → 内置 CID → Helvetica」回退链。
- **验证**：修复后 CI run #581 success（https://github.com/juemie233/ai-fashion-inspo/actions/runs/48777363667）；本地该文件 31 passed。
- **防复发**：见 §4「测试依赖本机绝对路径」；新增涉及文件/字体/二进制的测试必须用 `tmp_path` + mock 构造器，禁止依赖 `C:/...`、系统字体目录或本机安装路径。

### 2026-11-12｜backend：手写包名清单漏 python-multipart

- **来源**：`.github/workflows/ci.yml` 安装步骤注释（原始 run 链接未保留）。
- **失败现象**：整个 `test_storage.py` 导入失败，`RuntimeError: Form data requires "python-multipart"`，报错完全看不出是缺依赖。
- **根因**：CI 手写安装清单与 `backend/requirements.txt` 漂移；新版 FastAPI 把 multipart 校验提前到导入时。
- **修复**：CI 改为 `pip install -r requirements-dev.txt`，不再维护手写包名清单。
- **防复发**：依赖只改 requirements 文件，不动 CI 手写列表。

### 2026-11（日期不详）｜backend：hnswlib wheel 触发 SIGILL

- **来源**：`.github/workflows/ci.yml` 注释。
- **失败现象**：import hnswlib 即 `SIGILL`（exit 132），pytest 进程被杀，进程内无法捕获。
- **根因**：hnswlib 官方 manylinux wheel 携带 AVX 系编译标记，部分 GitHub runner CPU 不支持。
- **修复/规避**：CI `pip uninstall -y hnswlib`；聚类服务对缺失有 o2 降级路径，CI 用降级路径验证算法逻辑；hnsw 主路径在本地/生产（wheel 与 CPU 匹配）运行。
- **防复发**：不要把「只在部分 CPU 可运行」的扩展强加给 CI；依赖缺失/降级路径必须有测试覆盖。
