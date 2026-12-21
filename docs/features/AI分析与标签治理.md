# AI 分析与标签治理说明

> **状态**：现行（2026-12-20 审查修复补跑袜/鞋颜色恢复迁移；2026-12-19 存量袜类/鞋靴颜色恢复迁移批次已执行；2026-12-19 袜类/丝袜与鞋靴最终 item_type 恢复「颜色+单品」完整名；2026-12-18 帧级分析快照与可解释性、视频专用 Prompt 与支持率加权融合；2026-12-16 标签体系迁移：item_feature / 颜色拆分）｜编写日期 2026-11-01｜依据 `backend/app/services/ai_service/`、`ai_tag_saver.py`、`quality_*.py`、`tag_*.py`
> **一句话**：素材入库后由本地 Ollama 视觉模型提取标签并落库；标签通过别名 / 合并 / 批量编辑 / 健康扫描 / 聚类治理；质量审核与负样本初筛器形成「判定 → 纠错 → 学习」闭环。
> **前提**：所有推理在本机完成，素材不出内网；模型与提示词均按模型隔离配置。

---

## 1. 链路总览

```text
素材（图片 / 视频关键帧采样）
  │ POST /api/ai/analyze/{id}（创建单素材 batch_analyze 任务）或批量任务 batch_analyze
  ▼
Ollama 视觉模型（默认 qwen3-vl:8b-instruct）
  │ 原始响应（JSON，可能畸形）
  ▼
ai_parser：修复 / 提取 / 校验
  ▼
ai_tag_saver：标签标准化 → 关联素材（置信度）→ 主色写回
  ▼
ai_analysis_log：模型、prompt 版本、耗时、原始输出
  ▼
向量重建（CLIP）→ 可被以图搜图 / 相似推荐使用

质量审核（quality_check）：穿搭二分类 + 可选 AI 生成检测（默认关闭）→ quality_status
  ▼
误判纠错（quality_corrections）→ 人工判定保护
  ▼
负样本初筛器（quality_learner）：CLIP 向量 + 逻辑回归 → 前置拦截
```

---

## 2. AI 分析

### 2.1 触发方式

| 入口 | 说明 |
| --- | --- |
| `POST /api/ai/analyze/{id}` | 单素材分析：创建「1 个素材」的 `batch_analyze` 任务（`priority=10`、`force_retry=True`），由 worker 执行并受 GPU 互斥；插件入库后可自动触发 |
| `POST /api/ai/batch-analyze` | 批量任务（`batch_analyze`），支持暂停 / 恢复 / 取消 |
| `POST /api/ai/retry/{id}`、`/retry-all-failed` | 重试失败素材 |
| 后台任务 | 批量 / 组合分析均由 worker 执行，见 [异步任务体系](异步任务体系.md) |

**视频**：按内容过滤后的关键帧（混合场景检测+固定间隔、黑场/模糊/近重复过滤、元数据缓存）按视频时长/变化密度自适应采样 3~8 帧并逐帧分析（每帧使用 `基础 Prompt + 视频专用后缀`），同名标签按命中支持率加权融合：置信度 = 各帧最高置信度均值 × (0.6 + 0.4 × 支持率)，类别冲突按加权票数决定；高风险袜类/腿部姿态按风险分组只验证代表帧并整组共享判定，主色调按帧名次加权聚合取前 3；新增视频专属维度 `action`（动作/步态）、`shot_type`（镜头类型/转场）、`scene`（场景）逐帧提取与 `outfit_change`（换装/同套穿搭，融合阶段按帧单品/颜色集合推断）；`video_tag_min_frame_support` 可过滤单帧标签，融合摘要（帧索引/支持率/后缀版本/聚合主色/换装结果）写在多帧日志 `raw_response` 末尾；每帧时间戳/标签/置信度/成败另存 `ai_analysis_log.frame_details` 供详情页关键帧条带与分析详情展示「哪一帧支撑哪个标签」并点击定位时间点；不分析非图片/视频素材时接口返回 400。详见 [视频素材处理链路](视频素材处理链路.md) §4.1 / §4.1.1。

### 2.2 模型与提示词配置

| 配置 | 位置 | 说明 |
| --- | --- | --- |
| 默认视觉模型 | `.env` 的 `OLLAMA_VISION_MODEL` | 默认 `qwen3-vl:8b-instruct` |
| 模型级采样参数 / 超时 | `backend/model_configs.json` | 按模型名隔离（thinking 模型需要更大超时与 `num_predict`），未配置回退全局 |
| 提示词库 | `backend/prompt_library.json` | 全局命名提示词模板（稳定 id / 名称 / 备注 / 正文 / 隐藏内容快照）+ 模型当前绑定；未绑定模型回退 `settings.ai_analysis_prompt`（只读系统默认）。旧版 `prompt_configs.json` / `prompt_versions.json` 首次读取自动迁移，旧文件保留 |
| 视频专用 Prompt 后缀 | `.env` 的 `VIDEO_ANALYSIS_PROMPT_SUFFIX` | 视频逐帧分析时追加在基础 Prompt 末尾；置空关闭；版本哈希写入融合摘要 |
| 标签名长度上限 | `TAG_NAME_MAX_LENGTH` | 默认 12，超长截断/过滤 |

> 这些 JSON 都是**运行时数据**（本地维护），不入库；分析日志记录 `prompt_version`（提示词内容哈希前 8 位）、`prompt_id` / `prompt_name`（实际使用的模板快照）与 `model_version`，便于按版本追溯。

### 2.3 解析与落库

- **容错解析**（`ai_parser.py`）：兼容模型常见的畸形输出——注释、Python set、裸词数组、单引号、截断 JSON；
- **标签标准化**（`ai_tag_saver.py`）：名称归一化（全角→半角、去空白/标点、小写比较）、颜色词映射、裸单品词过滤、按名称查找或创建；
- **类别映射（2026-12-16 建立，2026-12-19 / 2026-12-21 修订）**：`items.features` → `item_feature`（其中 `格纹/条纹/碎花` → `material`）；`body_part` 类别已于 2026-12-21 从类别契约移除（库中 0 条）；**所有品类**的 `item_type` 统一保留「颜色+单品/关键款式」完整名（如 `白色衬衫`、`卡其色风衣`、`酒红条纹领带`、`深灰格纹百褶短裙`、`白色连裤袜`、`红色细跟高跟鞋`）——原 type 已带颜色前缀直接保留，原 type 只有基础名/款式但 `items.color` 有颜色时用 color 合成（如 `衬衫` + 白色 → `白色衬衫`），原 type 自带颜色语义（`小白鞋`/`黑丝`）不重复叠色；同时照常产出独立 `color` 关联；裸词/缺长度丝袜过滤不变（如 `丝袜`、`黑色丝袜`、裸 `袜子`/`鞋子`/`短裙` 仍丢弃 type、保留 color）；`items.color` 为 `无/无色/未知/不确定/none` 等占位值按空颜色处理；「红底」等鞋底细节不视为整体颜色（`尖头细跟红底高跟鞋` + 黑色仍合成 `黑色尖头细跟红底高跟鞋`）；历史 `wear_style` 兼容归入 `item_feature`；
- **高风险二次验证（2026-12-21 增强）**：
  - **袜类（`sock_verify.py`）**：对过膝袜/大腿袜/长筒袜等高混淆细分，使用底部 75% 下半身裁剪做定向验证；模型必须输出证据字段（`cuff_visible` / `cuff_position` / `bare_thigh_above_cuff` / `continuous_to_waist` / `crotch_connected` / `boot_shaft_cover`），由代码推导最终判定——只有「膝上独立袜口 + 袜口上方裸露大腿」才保留过膝袜/大腿袜，无袜口且连续到腰/裆部相连判连裤袜；证据不足/不确定/校验失败时不再保留过膝袜，深色/肤色保守降级为连裤袜，其它颜色丢弃该袜类单品。
  - **腿部姿态（`leg_posture_verify.py` + `utils/leg_posture.py`）**：主 Prompt 新增 `body_posture`（站/坐/蹲/跪/躺卧/动态）与蹲跪/坐/站/动态细分词表（含「单膝交错侧蹲」等）；`二郎腿` 硬约束为 `body_posture=坐姿` 且小腿/脚踝叠在另一条腿大腿/膝盖上，蹲/跪姿两腿交错不得判二郎腿。二次验证改用整图上下文（保留坐具/地面/臀部支撑信息），触发范围覆盖全部规范腿部姿态（不再只校验「双腿并拢」）；模型输出身体姿态/坐具支撑/前膝抬起/后膝着地/小腿叠大腿等证据字段，代码推导结论；证据指向蹲/跪姿时自动把误判的「二郎腿」纠正为「单膝交错侧蹲」，并同步修正落库前的身体姿态属性；验证失败则清空该腿部姿态标签。
  - **视频多帧**：袜类与腿部姿态均按风险签名分组（不同预测姿态分开），每组选代表帧验证一次、组内共享结论。
- **关联去重**：同一素材同一标签只保留一条，竞态用 SQLite `INSERT ... ON CONFLICT` 处理；
- **主色**：模型返回的 `dominant_colors` 清洗后写回 `inspirations.dominant_colors`（JSON 数组字符串）；
- **日志**：每次分析写 `ai_analysis_log`（`log_type=analysis`），含 `raw_response`、`prompt_version`、`prompt_id`、`prompt_name`、`model_version`、`processing_time_ms`、`error`；关联 `ai_extracted_tags` 快照（历史代码/文档中的 `ai_analysis_tag` 为旧称，表名以 ORM `AIAnalysisTag.__tablename__` 为准）。

### 2.4 分析队列与历史

- `GET /api/ai/queue`：分析队列统计（数据库任务队列口径）；
- 单素材与批量 / 组合分析**统一走 worker 任务队列**：`POST /ai/analyze/{id}` 创建
  1 个素材的 `batch_analyze` 任务（`priority=10`）；暂停 / 恢复 / 取消用任务接口
  （`POST /api/tasks/{id}/pause` 等）。原 API 进程内存队列接口（`/queue/pending`、
  `/active-analyses`、`/queue/pause|resume`）已于 2026-11-16 删除；
- `GET /api/ai/history`、`/history/{id}`、`/history/export`：历史与导出；
- `GET /api/ai/compare/{id}`、`POST /compare-batch`：多模型 / 多提示词结果对比；
- `POST /api/ai/history/{log_id}/apply`：把某次历史结果应用到素材；
- `GET /prompt-options`（当前模型提示词 + 全局提示词库命名模板）、`/history/model-names`、`/history/prompt-versions`、`/history/prompt-names`：A/B 与历史筛选选项。

---

## 3. 质量审核

### 3.1 判定模型

`quality_check` 任务先对每条素材做穿搭二分类；AI 生成检测仅在 `QUALITY_REVIEW_CHECK_AI_GENERATED=true` 时执行（**默认关闭：不审查任何素材的 AI 生成问题**）：

1. **穿搭二分类**：是否穿搭内容；
2. **AI 生成检测（可选，默认关闭）**：疑似 AI 生成（只标记，不直接拒绝，与质量状态正交）。关闭时不调用 AI 检测、不写 `is_ai_generated`（已有历史标记与本地出图不变量保留）。

结果写回 `inspirations`：

| 字段 | 取值 | 说明 |
| --- | --- | --- |
| `quality_status` | `pending` / `approved` / `rejected` | 当前状态；人工改过会记 `quality_reviewed_by='human'` |
| `quality_reason_code` | `not_outfit` / `single_item` / `partial` / `low_quality` / `ad` / `other`（+ 初筛器 `prefilter_reject`） | 结构化原因，支持筛选 |
| `quality_reason` | 自由文本 | 保留给人看 |
| `is_ai_generated` | 0/1 | 疑似 AI 生成；AI 检测关闭时审核不改写该列（历史标记与本地出图不变量保留） |
| `quality_reviewed_by` | `ai` / `human` | 人工判定优先，随机复审不覆盖 |

### 3.2 审核日志与复盘

- `ai_analysis_log`（`log_type=quality_check`）记录 `raw_output`（截断 2000 字符）、`prompt_hash`、`model_name`、`confidence`、`processing_time_ms`；
- `GET /api/ai/quality-stats` 提供通过率、原因分布、实测耗时、失败率告警；
- `GET /api/ai/quality-gray`：取 0.5~阈值之间的灰区样本按置信度降序，优先人工复审；
- 开启 AI 生成检测后：通过穿搭的素材必检；被拒素材按素材 ID 的 SHA-256 **稳定抽样**（`QUALITY_REJECTED_AI_SAMPLE_RATE`，默认 0.1），同一素材结论可复现。默认关闭时不执行该步。

### 3.3 误判纠错闭环

`quality_corrections` 表记录「原判定 / 纠正结果 / 错在哪类 / 备注」；提交纠错即：

- 改正素材的 `quality_status`；
- 置 `quality_reviewed_by='human'`（与翻案同一保护，后续随机复审不覆盖）；
- 保留原 AI 日志，可用于后续 prompt / 模型对比。

### 3.4 负样本初筛器

`quality_learner.py`：用 CLIP 图像向量训练**逻辑回归**，在 VLM 审核前做前置拦截。

| 项 | 规则 |
| --- | --- |
| 正样本 | `quality_status=approved` 且未删除的图片素材 |
| 负样本 | 垃圾桶内图片素材，**但 `隐私` 原因除外**（隐私图不是「穿得不好」，学进去会把露肤/私密场景判成低质） |
| AI 生成图 | `collect_samples` **排除 AI 生成**（废片会教初筛器「AI 特征=垃圾」，误杀日后采集素材） |
| 输入 | LanceDB 中的 512 维 CLIP 图像向量（垃圾桶素材向量保留可复用） |
| 模型 | sklearn 逻辑回归，CPU 秒级训练；落盘 `storage/quality_classifier/` |
| 阈值 | `QUALITY_CLASSIFIER_THRESHOLD`，默认 0.9；高置信度直接拒，低置信度仍走 VLM 复审 |
| 开关 | `QUALITY_PRECHECK_ENABLED`，默认 **false**（会改变既有审核口径，先观望） |

初筛器状态分四态：`hit` / `pass` / `skipped` / `disabled`（后加 `precheck` 规则态）。

---

## 4. 标签体系与治理

### 4.1 数据模型

- `tags`：名称、分类、排序、别名、层级、描述与 `is_legacy` 标记（无独立使用计数字段，使用次数实时聚合）；
- `inspiration_tags`：素材-标签关联 + `confidence`（字段级规则权重，不是模型校准概率）;
- `tag_history`：写操作前后快照，支持单条回滚；
- `tag_corrections`：AI 打标纠错（多标 / 类别错 / 名称不规范），用于聚合纠错率；
- `tag_aliases`：同义词归一化到主标签（历史文档曾误写为 `tag_alias`）。

**分类**是自由字符串，当前约定 17 类（真源为 `shared/types/inspiration.ts` 的 `TAG_CATEGORIES` / `TAG_CATEGORY_LABELS`，Web/Mobile 均从该真源展开）：

| 类别 | 中文名 | 说明 |
| --- | --- | --- |
| `style` | 风格 | 风格体系 |
| `item_type` | 单品 | 基础单品名；袜类/丝袜与鞋靴保留「颜色+单品」完整名（如 `白色连裤袜`、`红色细跟高跟鞋`），其它品类颜色走 `color` 关联 |
| `color` | 颜色 | 颜色/复合颜色词 |
| `item_feature` | 单品特征 | `items.features` 的规范类别（2026-12-16 新增） |
| `design_detail` | 款式细节 | 袖型/领型/腰位/口袋等整体设计细节 |
| `material` | 面料 | 面料/材质/质感；`格纹/条纹/碎花` 归此类 |
| `fit` | 版型 | 合身度与整体轮廓 |
| `attribute` | 属性 | 图片属性 |
| `atmosphere` | 氛围 | 环境氛围 |
| `expression` | 模特表情 | 表情 |
| `leg_posture` | 腿部姿态 | 可验证的腿部姿态（含二郎腿、单膝交错侧蹲等蹲跪/坐/站/动态细分，受 body_posture 门控与二次验证约束） |
| `action` | 动作/步态 | 视频逐帧可见动作（行走/转身/回眸/摆拍等，2026-12-18 新增） |
| `shot_type` | 镜头类型/转场 | 视频镜别/机位/转场（全身景/仰拍/转场帧等，2026-12-18 新增） |
| `outfit_change` | 穿搭变化 | 视频融合阶段推断的「换装 / 同套穿搭」（2026-12-18 新增） |
| `scene` | 场景 | 视频逐帧可见场景（室内/街道/咖啡店等，2026-12-18 新增） |
| `outfit` | 穿搭大标签 | 人工/合集精选层 |
| `free` | 自定义 | 自由标签 |

> 当前库没有 `season` 类别，也没有 `body_part` 类别（2026-12-21 从类别契约移除）；旧文档中的「季节」已删除。`body_part` 历史上被 `items.features` 占满（2026-12-16 审计 9,903 个），迁移后其历史词分别进入 `item_feature` / `material` / `item_type`（见 [标签体系第一步审计](标签体系第一步审计-2026-12-16.md)）。

### 4.2 治理操作

| 能力 | 服务 / 接口 | 说明 |
| --- | --- | --- |
| CRUD / 合并 | `tag_crud.py`、`POST /tags/merge`、`/merge-batch` | 合并时重指向关联与别名，预查存在性 |
| 别名 | `tag_alias.py`、`/aliases` | 同义词归一，建议接口 `/alias-suggestions` |
| 批量高级编辑 | `tag_batch_edit.py`、`POST /tags/batch-edit` | 正则替换 / 前后缀 / 归一化 / 正则合并；`dry_run` 与执行同一实现 |
| 历史与回滚 | `tag_history_service.py`、`GET /history`、`POST /history/{id}/rollback` | before/after 快照；回滚做冲突检测 |
| 健康扫描 | `tag_health.py`、`POST /health/scan`、`GET /health/{issue_type}` | 孤儿 / 低频 / 低质命名 / 疑似重复；健康评分 |
| 自动聚类 | `tag_cluster.py`、`POST /clusters/scan`、`/clusters/apply` | 名称相似优先 + 共现辅助；只产建议，人工确认后应用 |
| 网络分析 | `tag_graph.py`、`POST /network/analyze` | 标签传播社区发现、度/介数中心度、桥接节点；支持暂停续算 |
| 效果分析 | `tag_effect.py`、`/effect/*` | 热度升降、组合排行、覆盖度、来源分布 |
| 颜色剥离 | `tag_color_strip.py`、`/color-strip/*` | `item_type` 中的颜色前缀剥离 + 撞名合并 + 补建独立 `color` 关联；跳过袜类/丝袜与鞋靴（保留颜色完整名） |
| 纠错反馈 | `tag_correction_service.py` | 详情页「标错了 / 漏标了」落库，供质量看板统计 |
| 标签体系迁移 | `tag_taxonomy_migration.py`、`backend/scripts/migrate_tag_taxonomy.py` | `body_part` 清理（features→item_feature、图案→material、基础单品→item_type）+ 颜色剥离；支持 dry-run |

> 上表是**能力总览**；每个能力的页面交互、API 契约、表结构与验收标准见 [高级标签管理页面](高级标签管理页面.md)。

### 4.3 标签规模与性能约束

- 标签库 **约 1.8 万**（2026-12-16 迁移后 17,876 个；迁移前只读审计为 25,181 个；其中 `item_feature` / `item_type` 长尾占大头），`GET /api/tags` 一次约 **4.3 MB / 8 秒**（2026-11 实测量级，迁移后会随标签数下降）；
- 移动端与 Web 都走**会话级缓存**，避免重复下载；
- 移动端标签墙必须虚拟列表 + 默认 60 条 + 搜索最多 200 条，否则 JS 线程阻塞导致 ANR；
- 批量合并走 `merge-batch`（一次请求代替 N 次），SQLite `IN(...)` 分片（默认 500）避免变量上限。

---

## 5. 关键配置

| 配置 | 默认 | 作用 |
| --- | --- | --- |
| `OLLAMA_VISION_MODEL` | `qwen3-vl:8b-instruct` | 分析模型 |
| `ANALYZE_CONCURRENCY` | 见配置 | 批内并发；越大显存压力越大 |
| `QUALITY_PRECHECK_ENABLED` | false | 初筛器总开关 |
| `QUALITY_CLASSIFIER_THRESHOLD` | 0.9 | 初筛自动拒绝阈值 |
| `QUALITY_AUTO_TRASH_REJECTED` | false | 审核拒绝后自动入垃圾桶 |
| `QUALITY_REVIEW_CHECK_AI_GENERATED` | **false** | 质量审核是否审查 AI 生成问题；默认关闭：不检测任何素材、不改写 `is_ai_generated` |
| `QUALITY_REJECTED_AI_SAMPLE_RATE` | 0.1 | 开启 AI 生成检测后，被拒素材的 AI 检测抽样率 |
| `TAG_NAME_MAX_LENGTH` | 12 | 标签名长度上限 |

---

## 6. 排障

| 现象 | 排查 |
| --- | --- |
| 分析全部失败 | `curl 127.0.0.1:11434/api/tags` 看 Ollama；模型名是否与配置一致；任务会按可恢复错误重试 2 次 |
| 分析成功但无标签 | 看 `ai_analysis_log.raw_response`：模型返回空 / 格式异常 / 标签被长度与裸词规则过滤 |
| 同名标签重复 | 是否走了 `tag_alias` 归一；检查 `tag_normalizer` 归一化是否覆盖 |
| 标签墙卡死 / ANR | 是否绕过虚拟列表与 200 条上限；是否命中会话缓存 |
| 初筛器误杀 | 看 `quality_status` 与日志 `precheck`；调低阈值或关闭 `QUALITY_PRECHECK_ENABLED` |
| 初筛器学偏 | 检查负样本是否混入 `隐私` 或 AI 生成图；看 `quality_learner` 状态里的分层计数 |
| 审核后「疑似 AI」没有新增 / 每张只调用一次 VLM | 预期行为：`QUALITY_REVIEW_CHECK_AI_GENERATED=false`（默认）不审查 AI 生成问题；需要检测时改为 `true` 并重启后端/worker |
| 审核结果被随机复审覆盖 | 人工判定（`quality_reviewed_by=human`）不应被覆盖；若被覆盖查 `force` 路径 |

---

## 7. 相关文档

- [CLIP编码说明](CLIP编码说明.md)——图像向量与相似检索
- [异步任务体系](异步任务体系.md)——批量分析、质量审核、标签扫描的执行与暂停/取消
- [人物详情页增强方案](人物详情页增强方案.md)——人物侧的标签画像
- [CLAUDE.md](../../CLAUDE.md)——负样本口径与软删除约定

---

## 8. 2026-12-15 批量/组合分析审查修复

对批量分析（`batch_analyze`）、组合分析（`multi_analyze`）、单图分析、失败重试、应用到素材与任务中心全链路审查后的修复口径（代码以此为准）：

- **自动删图仅限显式批量**：`POST /api/ai/batch-analyze` 创建的任务 payload 带 `auto_delete_no_content=True`，且 `AUTO_DELETE_NO_CONTENT_IMAGES=true` 时才物理删除「无穿搭内容」图片；单图分析 `/ai/analyze/{id}`、上传自动分析、`/ai/retry/{id}`、`/ai/retry-all-failed`、`/ai/history/batch-retry`、`/ai/retag/{tag_id}` 一律不自动删图。旧队列任务（payload 无字段）也不会删图。
- **分析入口鉴权**：上述批量/单图/重试/重打标签入口（及 `history/batch-retry`）已纳入 `DESTRUCTIVE_ROUTES`，配置 `API_KEY` 后需 `X-API-Key`。
- **取消不写假成功**：`Asyncio.CancelledError` 在图片/视频分析路径中回滚并原样上抛，不写 `error=None` 的成功日志；成功日志必须有模型原始输出。分析日志写入失败会使本次结果判失败（任务可重试），不再出现「标签已提交但任务成功、无日志可追溯」。
- **日志与应用标记**：`ai_analysis_log.apply_tags`（迁移 `a9b8c7d6e5f4`，历史数据回填 true）记录本次结果是否合并到素材正式标签。`apply_tags=False` 的组合分析只写日志与快照，不计入 `unanalyzed`、批量跳过与素材 `analysis_status=done`；历史/模型统计仍可统计所有尝试。**人工把某条日志应用到素材后，该日志的 `apply_tags` 置为 true**（任务级 `log_apply_tags` 旧值随快照保存，批量回滚恢复原值），确保应用后的素材立即离开未分析口径；素材列表/详情、列表筛选、队列与管理页统计统一只认已应用日志（任意一次已应用成功优先于后续失败重试）。
- **组合幂等按任务隔离**：`multi_analyze` 的已完成项按「本次任务创建之后写入的成功日志」判定（`AIAnalysisLog.created_at` 改为应用侧微秒时间）；新任务重跑同一提示词版本不会被历史日志空跑，暂停/恢复/自动重试可续算；默认提示词在执行时解析为当前模型 Prompt 并记录真实 `prompt_version`，进度从已完成项起步。
- **组合不支持自动应用标签**：`is_multi` 且 `apply_tags=true` 直接 400；组合结果只写分析历史与标签快照，人工对比后在历史中点「应用」（应用会把该日志标为已应用，可追溯/可回滚）。这避免「最后一个组合覆盖前面全部组合」与每组合重复重建向量。
- **重试保留原上下文**：三个重试入口从原失败日志恢复模型、Prompt 版本与 `apply_tags` 语义；组合失败按组合建 `multi_analyze` 重跑，不再静默改用默认模型 + 默认 Prompt + 应用标签。Prompt 文本按模型+版本恢复，缺失时回退当前 Prompt 并在响应的 `prompt_fallbacks` 标注；重试/重打标签不自动删图。
- **视频与图片同口径**：组合分析视频抽帧失败写失败日志并计入失败/不可用（全部不可用不再报成功）；视频逐帧接入袜类/腿部姿态二次验证（按风险签名分组选代表帧，不同姿态分开验证）；`apply_tags=False` 的视频分析不再写主色调。
- **应用到素材**：按日志原始响应恢复 `dominant_colors`，提交后登记文本向量重建队列；标签、主色、向量保持一致。历史日志无标签快照时只复用仍存在的标签，**不因应用历史日志复活已删除标签**；单条「历史应用」同样纳入破坏性接口 API Key 鉴权。
- **对比与边界**：单素材对比的 `tag_diff` 仅用成功日志且至少 2 条；历史/对比排序用 `(created_at, id)`；删除日志/重试只处理标签分析日志；批量/重试请求限长（去重后 30000）、输入分片、总分析数上限 100000；`compare-batch` 拒绝重复 ID/布尔值；`/retry/{id}` 过滤垃圾桶。
- **组合/视频不可用可观测**：任务 result 增加 `success_count/failed_count/already_analyzed/unavailable/skipped_by_inflight/total_requested/prompt_fallbacks/auto_delete_no_content` 等字段；`auto_deleted/unavailable` 会在完成提示与任务中心摘要中展示。
- **提交入口串行化**：API 单进程内 `/ai/analyze`、`/ai/batch-analyze`、`/ai/retry*`、`/ai/history/batch-retry`、`/ai/retag` 的「查 inflight → 建任务」经进程内 `asyncio.Lock` 串行，避免并发提交同时通过检查；跨进程/多实例部署仍需后续用素材级领取表或唯一约束兜底。
- **解析与配置/恢复口径补充**：标签名必须包含中文（允许 `JK制服`/`V领`/`A字`/`H型` 等中英数字混写）；纯英文/纯数字单位标签在解析与名校验两端都会被拒绝，旧英文时尚词（`Lolita`/`Y2K`/`CleanFit`/`Oversized`）在标准化时汉化到 `洛丽塔`/`千禧风`/`清爽简约`/`宽松`；图片模型判定「无穿搭内容」的合法全空 payload 会清掉旧 AI 标签（解析失败/全被合规规则过滤仍保留旧标签）；组合分析的已完成项按 `AIAnalysisLog.task_id` 隔离（旧 NULL 日志才回退时间窗口），并发任务只有分析上下文重叠时才互相让位；零标签成功组合不参与推荐；提示词库使用原子替换写入并保留隐藏内容快照（旧 `prompt_configs.json` / `prompt_versions.json` 兼容迁移）。
- **标签全中文治理与存量汉化（2026-12-21）**：Prompt（默认与运行时三套模板）、预设标签、解析器与标签名校验统一执行「必须包含中文、允许中英混写」；校验不再保留纯英文白名单。存量迁移把 `Oversized`/`Oversized版型`/`oversized版型` 合并到 `宽松`/`宽松版型`，`CleanFit` 更名 `清爽简约`，`Lolita` 合并到 `洛丽塔`，`Y2K` 更名 `千禧风`，`40cm`/`55cm`/`70cm` 更名 `40厘米`/`55厘米`/`70厘米`；素材关联与 `ai_extracted_tags` 历史快照一并迁移并去重（5 个原地改名、4 个合并，影响 160 个素材），迁移前已备份。

---

## 9. 2026-12-16 标签体系迁移实施

依据 [标签体系第一步审计](标签体系第一步审计-2026-12-16.md)，已执行一次数据迁移（脚本 `backend/scripts/migrate_tag_taxonomy.py`，支持 `--apply` / 默认 dry-run；无表结构变更）：

- **body_part 清理**：共调整 9,936 个标签类别：`item_feature` 9,760、`item_type` 173（含 33 个原本落在 design_detail/material/fit 的单品基础名）、`material` 3（格纹/条纹/碎花）。迁移后 `body_part` 类别无标签，2026-12-21 从类别契约移除（保留历史审计记录，不做数据删除）。
- **颜色拆分**：`item_type` 颜色前缀剥离 3 轮（处理「粉色豹纹连衣裙」这类叠加前缀）：重命名 3,078、合并 7,305、重指向 99,126 条关联、补建独立 `color` 关联 9,129 条；`item_type` 标签数 13,080 → 5,948。
- **历史快照保护**：合并删除颜色前缀源标签前，先把 `ai_extracted_tags` 快照迁移到基础单品并补颜色标签快照；快照数 1,109,377 → 1,114,236，没有因标签合并丢失历史。
- **第二轮继续拆分剩余 11 个颜色前缀 item_type**（`白色短袖`、`深蓝色水手领`、`白色荷叶边裙摆`、`深蓝色泡泡袖`、`黑色短袖`、`白色水手领`、`黑色长袖`、`迷彩短袖`、`浅蓝色汉服`、`紫色水手领`、`米白色毛绒领`）：允许跨类别合并但**保留基础标签原类别**（短袖/水手领/荷叶边裙摆/泡泡袖/长袖/毛绒领仍为 design_detail，汉服仍为 style），源 item_type 合并进基础标签并补建独立 color 关联；合并 11 个、重指向 22 条关联、补建颜色关联 29 条。当前库 `item_type` 已无颜色前缀标签。
- **第一轮迁移后类别分布**：item_feature 9,760、item_type 5,948、design_detail 1,150、material 384、color 339、outfit 67、fit 66、leg_posture 44、style 40、attribute 34、atmosphere 26、expression 18；标签总数 25,181 → 17,876（颜色合并删除 7,305 个源标签）；第二轮再合并 11 个源 item_type。
- **低使用标签不自动删除**：保持原标签不变；已用现有聚类算法（`threshold=0.75`、关闭共现加成）生成合并建议：共 1,652 组，其中 1,405 组含使用 ≤1 次标签，结果在 `G:/fashion-inspo-storage/audit/tag-taxonomy-20261216/migration-run/low_usage_cluster_suggestions.json`，由人工确认后再应用。
- **健康度扫描口径**：颜色拆分后，存量 `noncompliant` 只检查缺长度丝袜/无长度袜类泛称；`item_type` 的裸鞋/裸裙基础名不再因“没有颜色”被误报（颜色由独立 `color` 关联表达）。
- **2026-12-19 口径修订（袜类/鞋靴恢复颜色完整名）**：`ai_tag_saver.iter_extracted_tags` 对袜类/丝袜与鞋靴输出 `白色连裤袜`、`红色细跟高跟鞋` 等「颜色+单品」完整 `item_type`（同时保留独立 `color` 标签）；`tag_color_strip` 治理跳过这两类标签；视频换装推断先用 `base_item_type_for_compare` 剥掉这两类颜色前缀，避免同款不同色误判换装；裸词与缺长度丝袜（如 `丝袜`、`黑色丝袜`）仍按原规则丢弃 `item_type`。
- **2026-12-21 口径修订（所有品类 item_type 保留颜色完整名）**：AI 打标的所有 `item_type` 都保留「颜色+单品/关键款式」完整名（如 `白色衬衫`、`卡其色风衣`、`酒红条纹领带`、`深灰格纹百褶短裙`），不再把颜色拆出后落库成 `衬衫`/`风衣`/`条纹领带`/`格纹短裙` 这类泛化标签；独立 `color` 关联仍照常产出；默认 Prompt 同步补充领带/衬衫/风衣/裙装的完整名示例与反例；`base_item_type_for_compare` 对所有品类先剥颜色前缀，保证视频换装推断不受颜色词光线差异影响。存量历史标签仍以现有库为准，重新分析后使用新口径。
- **备份与恢复**：首次迁移前备份 `G:/fashion-inspo-storage/audit/tag-taxonomy-20261216/migration-run/pre_live_migration.db`，第二轮拆分前备份 `pre_remaining_split.db`；回滚时恢复对应备份并重启后端/worker。
- **后续动作**：本次迁移后必须重启后端与 worker，避免旧进程继续按旧类别写入；低使用聚类建议由人工复核。迁移脚本/执行记录/审计导出都在 `G:/fashion-inspo-storage/audit/tag-taxonomy-20261216/`（本地数据，不入库）。

---

## 10. 2026-12-19 存量袜类/鞋靴颜色恢复迁移批次

对应「袜类/丝袜与鞋靴最终 item_type 恢复颜色完整名」的存量数据迁移（脚本 `backend/scripts/migrate_tag_color_restore.py`，服务实现 `backend/app/services/tag_color_restore.py`；默认 dry-run，`--apply` 先自动备份整库快照与迁移明细 JSON 再单事务写库）：

- **判定规则**：只处理 `category=item_type` 且属于袜类/鞋靴、当前仍是基础名（未带颜色前缀/颜色语义）的标签；读取关联素材最近一次可用分析日志（`log_type=analysis`、`apply_tags` 为真、无错误），按视频帧分隔解析原始响应的 `items[].type/color`，只取同大类（袜类/鞋靴）候选：展示名以基础名结尾/基础名一致优先，否则按最长公共子串相似度匹配；同日志多帧多颜色按出现次数多数投票，平票判 `ambiguous`，无日志/无候选判 `unresolved`，均保留原基础关联不猜测。
- **迁移动作**：新建/复用「颜色+基础名」目标 `item_type` 标签（`source=ai_generated`）；把 `inspiration_tags` 关联与 `ai_extracted_tags` 历史快照迁移到目标标签（同素材/日志已有目标时去重；已存在的手动关联置信度/来源保持不变）；删除与目标名同名的冲突别名（避免后续 `get_or_create_tag` 又被归一化回旧基础标签）；基础标签标记 `is_legacy=True`（不物理删除，保留审计与历史）；受影响现存素材登记到向量回填攒批队列（`pending_vector_backfills`），并写审计日志 `tag_color_restore`。
- **dry-run 计划（执行前实测）**：基础标签 861 个、基础关联 51,436 条；可解析 51,109 条、ambiguous 250 条、unresolved 75 条、noop 2 条、类别冲突 0 条；目标标签 2,117 个（已存在 8、新建 2,109）；待移除冲突别名 1 个（`黑色尖头细跟高跟鞋` 原指向 `尖头细跟高跟凉鞋`）；受影响素材 31,228 个。
- **apply 实测结果**：迁移关联 51,109 条（其中新插入目标关联 51,106 条，3 条目标关联已存在）、迁移历史快照 48,993 条、新建目标标签 2,109 个、标记 legacy 基础标签 861 个、移除冲突别名 1 个、登记向量待回填 31,228 条；剩余 327 条关联保留在基础标签（ambiguous 250 + unresolved 75 + noop 2），集中在 47 个基础标签（如 `连裤袜` 79 条、`光腿神器` 66 条、`尖头细跟高跟鞋` 35 条），后续可按需人工处理/重新分析。
- **备份与回滚**：写库前整库快照 `G:/fashion-inspo-storage/_db_backups/fashion_inspo_before_tag_color_restore_20261219_205319.db`；迁移明细 JSON `G:/fashion-inspo-storage/backups/tag_color_restore_20261219_205319.json`（含基础标签、新建目标、移除别名与分组迁移的素材 ID 列表）。回滚可恢复整库快照后重启后端/worker；脚本可用 `python backend/scripts/migrate_tag_color_restore.py` 复跑 dry-run 核对幂等（复跑结果为 0 条可解析、327 条保留），`--apply` 已无新迁移计划。
- **后续动作**：迁移后需重启后端/worker 让进程缓存/新分析口径一致；向量待回填队列需通过「一键回填/向量回填任务」消费；legacy 基础标签仍会出现在健康扫描的未使用/低频口径中，可按需清理或保留。
- **2026-12-20 审查修复补跑**：修复 `袜子`/`鞋子` 以「子」结尾未命中袜/鞋后缀导致漏识别/漏迁移，以及「红底高跟鞋」被 `红底` 误判为已带颜色、`无/未知` 占位颜色生成无效目标名后，补跑迁移：解析并迁移 25 条关联（创建 `白色袜子`、`白色鞋子`、`米白色袜子`、`粉色袜子`、`黑色卡通图案袜子` 5 个目标标签）、迁移历史快照 29 条、标记 legacy 基础标签 3 个；备份 `G:/fashion-inspo-storage/_db_backups/fashion_inspo_before_tag_color_restore_20261220_081805.db` 与 `G:/fashion-inspo-storage/backups/tag_color_restore_20261220_081805.json`。
