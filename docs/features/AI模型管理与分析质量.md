# AI 模型管理与分析质量（`/models` 页）

> **状态**：现行（2026-12-21 按代码盘点；参数调优已按 [参数调优重构](参数调优重构.md) 改造，提示词库 CRUD 已上线）。真源：
> `web/src/views/ModelManageView.vue`、`web/src/components/model/`、`web/src/stores/aiModels.ts`、
> `backend/app/routers/ai_models.py`、`backend/app/routers/ai_settings.py`。
> 打标/审核的**业务语义**见 [AI分析与标签治理](AI分析与标签治理.md)；本地出图模型见
> [ComfyUI环境与出图模型](ComfyUI环境与出图模型.md)。本文讲**这个页面能做哪些操作、参数改哪里生效**。

## 1. 一句话

一个页面串起「装模型 → 调参数 → 跑批量分析 → 审被拒素材 → 看分析质量」五件事，对应五个页签。

| 页签 | 组件（行数） | 回答什么问题 |
| --- | --- | --- |
| 模型管理 | `ModelListPanel`(719) | 有哪些模型、装没装、显存够不够、怎么下载/更新/切换 |
| 质量审核 | `ReviewPanel`(522) | 被拒的素材长什么样、要不要翻案、要不要清掉 |
| 标签分析 | `AnalysisPanel`(239) + `AnalysisQueueOverview`(334) + `AnalysisHistoryCard`(772) + 3 个弹窗 + `MultiModelAnalyzeCard`(173) | 批量分析跑得怎么样、单条结果如何、多模型/多批次怎么比 |
| 参数调优 | `SettingsPanel`(350) + `SettingsParamsTab` / `SettingsPromptTab` / `SettingsModelsTab` + `SettingsTestCard` | 选任意模型改参数/Prompt、跑单图、看/复制模型配置；全局默认与覆盖边界在哪 |
| 分析质量 | `QualityPanel`(316) + `QualityLearnerCard`(120) + `QualityInsightsPanel`(193) | 打标质量指标、负样本初筛器的训练/状态/回滚 |

## 2. 模型管理

| 能力 | 说明 |
| --- | --- |
| 连接状态 | Ollama 是否可达；不可达时列表与下载全部禁用并给引导 |
| GPU 显存 | 自动轮询 + 短时趋势折线（「已用显存」），用来判断要不要卸载模型 |
| 模型列表 | 每个模型的详情（大小/参数/量化）、更新、复制（另存一个 tag）、删除 |
| 设为活跃 | 视觉模型与 **embedding 模型分开选**（`PUT /models/active`、`/models/embedding-active`） |
| 下载队列 | 多模型排队（同名去重），进度走 **SSE 流式**而不是轮询 |
| 卸载模型 | 释放显存（`POST /unload-model`），跑 ComfyUI 出图前常用 |
| 使用统计 | `GET /model-stats`：各模型调用次数/耗时等 |

对应端点（`/api/ai` 前缀）：`GET /models`、`GET /status`、`GET /gpu-stats`、`POST /models/pull`、
`POST /models/{name}/update`、`POST /models/copy`、`DELETE /models/{name}`、`PUT /models/active`、
`PUT /models/embedding-active`、`POST /unload-model`、`GET /model-stats`、`GET /models/{name}/detail`。

## 3. 质量审核

- 顶部三态统计：待审核 / 已通过 / 已拒绝；
- **AI 生成检测默认关闭**（`QUALITY_REVIEW_CHECK_AI_GENERATED=false`）：质量审核只判穿搭质量，不审查任何素材的 AI 生成问题，不调用 AI 检测、不改写已有 `is_ai_generated`；需要时在 `.env` 设为 `true` 并重启后端/worker（开启后通过必检、被拒按 `QUALITY_REJECTED_AI_SAMPLE_RATE` 抽样）；
- 未通过素材网格：**原因筛选下拉里带数量**，一眼看出哪类拒绝最多；
- 单条「标记为通过」（翻案）、批量「通过」、批量「移入垃圾桶」——
  批量移入垃圾桶走软删除且 `trash_source=auto`（负样本仍会计入，见 [素材生命周期与垃圾桶](素材生命周期与垃圾桶.md) §6）；
- 批量删「已拒绝素材」是另一条路径：`DELETE /api/inspirations/quality-rejected`（软删、可恢复）。

## 4. 标签分析

| 组件 | 作用 |
| --- | --- |
| `AnalysisPanel` | 选素材/范围发起批量分析，展示当前批次 |
| `AnalysisQueueOverview` | 队列概览：排队/运行/完成数，运行中可暂停/取消 |
| `AnalysisHistoryCard` | 历史列表（772 行）：按时间/状态筛，点开看单条结果 |
| `AnalysisDetailModal` / `AnalysisCompareModal` / `AnalysisCompareBatchModal` | 单条结果、任选两条对比、两批对比 |
| `MultiModelAnalyzeCard` | 同一批素材用不同模型跑，横向比标签质量 |
| `AnalysisTaskResultsCard` | 最近完成的组合分析任务列表，点击进入任务级对比/推荐 |
| `AnalysisTaskCompareModal` | 组合指标汇总、推荐组合、应用前预览、批量应用与回滚 |

分析任务本身跑在 worker 上（任务类型 `batch_analyze` / `multi_analyze`；应用/回滚为 `apply_analysis`），本页负责触发、查看以及把推荐组合应用到素材。

- **分析历史操作列**：所有行级按钮统一使用 `medium` 尺寸，避免图标按钮过小难点击。
- **分析结果对比弹窗**：可在弹窗内任选两条记录（默认首末两次成功分析，可左右交换）并排对比；按日志的提示词信息（`prompt_version` / 隐藏内容快照 / 名称快照）还原当时提示词原文（找不到时明确提示，不冒充当前 Prompt），同时展示耗时差、标签数量差、共同/独有标签、类别计数差与解析结果。
- **命名提示词库**：全局共享的命名提示词模板（`prompt_library.json`）：新建 / 编辑 / 复制 / 删除 / 搜索，模型可绑定其中一条或回退只读系统默认 Prompt；正文每次修改自动保留隐藏内容快照，旧分析日志对比仍能还原当时原文；仍被模型绑定的提示词禁止删除。组合分析的提示词选项使用稳定模板 id，不再使用“版本 #1/#2/#3”序号。分析日志新增 `prompt_id` / `prompt_name` 名称快照，历史列表可按提示词名称显示与筛选。

## 5. 分析配置与调优（改哪里、何时生效）

> 详细设计与接口见 [参数调优重构](参数调优重构.md)。第一批已完成「业务修正 + 信息架构」；
> 提示词库 CRUD 已于 2026-12-21 落地（替代旧版本历史），草稿试跑待做。

**作用域**：全局默认（`.env` / 代码默认，只读）→ 模型参数覆盖（`model_configs.json`）+ 全局提示词库（`prompt_library.json`，模型绑定其中一条模板）。
调参页可编辑任意可用模型（已安装视觉模型 ∪ 已配置模型 ∪ 当前激活模型），**不切换激活模型**；
激活切换仍在「模型管理」。

| 子页 | 内容 | 生效方式 |
| --- | --- | --- |
| 参数与采样 | 超时 10~300 s、Temperature、Top P、Top K、Max Tokens、上下文窗口、思考模式 | 单请求 `PUT /ai/config` 原子保存；下一次分析生效；与默认相等的字段自动取消覆盖 |
| 分析 Prompt | 全局命名提示词库 CRUD（名称/备注/正文/hash/使用模型）、搜索、当前模型绑定与恢复系统默认；旧版 `prompt_configs.json` / `prompt_versions.json` 首次读取自动迁移，旧版本进入隐藏快照 | 保存/绑定后下一次分析生效；试跑需先保存（草稿试跑待做） |
| 试跑 | 单图即时测试（按所选模型**已保存**的 Prompt/参数；不落库） | 试跑只读已保存配置；有未保存修改会提示 |
| 模型配置 | 只读全局默认、全部可用模型总览、清除参数/Prompt 覆盖、跨模型复制 | 清除/复制立即写文件；有未保存修改时确认文案会警告草稿丢失 |

- **置信度阈值已删除**：`AI_LOW_CONFIDENCE_THRESHOLD` 全仓无消费者，且标签置信度主要由解析器固定给 0.8/0.85；界面、接口、配置与文档已移除。
- **人物简介 Prompt** 已迁到人物管理页头「AI 简介模板」按钮；**重置所有数据** 已迁到 `/admin?tab=maintenance`「数据维护」。
- **旧接口移除**：`/ai/settings`、`/ai/sampling-params` 由 `/ai/config` 与 `/ai/model-config/*` 取代；旧外部脚本需同步调整。
- **旧 `model_configs.json` 中等于全局默认的遗留键**：界面不显示为覆盖；保存参数或清除覆盖后自动清理（待该模型任一次保存）。

> **`backend/model_configs.json` 已入库，但运行时会被后端重写**：提交前先 `git diff backend/model_configs.json`，
> 只提交**有意修改的默认值**；界面操作产生的 diff 用 `git checkout -- backend/model_configs.json` 丢掉
> （CLAUDE.md「Git 提交格式」有同款约定）。

## 6. 分析质量

- 质量指标面板：按标签维度看打标质量（哪些标签过用/欠用）；
- 负样本初筛器（`QualityLearnerCard`）：状态、训练、回滚——训练数据来自垃圾桶（排除 `隐私` 与 AI 生成图）；
- 洞察面板：拒绝原因分布、误判纠错的沉淀效果。

阈值 `quality_classifier_threshold`（默认 0.9，宁缺毋滥）在 [配置项参考](../overview/配置项参考.md) 里可查。

## 7. 常见坑

1. **改了采样参数没生效**：确认保存的是当前编辑模型（作用域条）且是下一次分析；仍怀疑 Ollama 缓存/显存占用时，`POST /unload-model` 后再跑。
2. **下载队列卡在 0%**：Ollama 在拉大模型时磁盘/带宽占满；SSE 断开不会中断后端下载，刷新页面可续看。
3. **分析超时**：单条 10~300 s 上限，视频/大图会顶到上限；不是模型坏了，先降并发（`ANALYZE_CONCURRENCY`）。
4. **翻案后列表没变**：质量审核页有分页与筛选，翻案只改单条状态，取消筛选再看。
5. **`model_configs.json` 每次提交都脏**：界面改参数就会重写该文件，按 §5 的约定处理。

## 8. 相关文档

- [AI分析与标签治理](AI分析与标签治理.md) — 打标链路、质量审核判定、负样本初筛、标签体系
- [参数调优重构](参数调优重构.md) — 分析配置工作台、全局默认+模型覆盖、接口迁移与第二批计划
- [素材生命周期与垃圾桶](素材生命周期与垃圾桶.md) — 被拒素材进垃圾桶的语义与负样本排除
- [ComfyUI环境与出图模型](ComfyUI环境与出图模型.md) — 本地出图用的模型与显存取舍
- [配置项参考](../overview/配置项参考.md) — `AI_*` / `OLLAMA_*` / `QUALITY_*` 全部默认值
