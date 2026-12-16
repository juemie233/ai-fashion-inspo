# 移动端 UI / 设计审查与优化方案

> **状态**：现行（**已实施 2026-11-01**，实施记录与偏差见 §9；版本 0.8.0 / versionCode 33；2026-12-16 复核：本文是 0.8.0 时点的审查与规范快照，之后新增能力以 [移动端](移动端.md) 能力表为准）
> **日期**：2026-11-01
> **审查范围**：`mobile/app/**` 全部 13 个路由页面 + `mobile/components/**` 全部 12 个组件 + 主题/常量/状态层（`hooks/useInspirations.ts`、`services/api.ts` 类型、`app.json`）
> **结论**：不是「配色难看」，而是**没有设计系统**——24 个文件里散落 377 处颜色字面量、11 种字号、13 种圆角、3 套页头、3 种卡片规格、4 份重复的分类中文表；另有 10 处会影响可用性的具体缺陷（首屏无加载态、断网显示「还没有素材」、人物搜索逐字发请求、横图大片灰边、竖屏视频挤成一条、8 组文字对比度不达标、触控目标 20–28px 等）。

---

## 1. 审查方法与证据

不是凭观感下判断。下面所有数字都来自对 `mobile/app` + `mobile/components` 的脚本统计（2026-11-01）：

| 指标 | 实测 | 含义 |
| --- | --- | --- |
| 颜色字面量（`#xxxxxx`） | **377 处 / 24 个文件** | 没有颜色令牌，改一次品牌色要动 24 个文件 |
| 品牌色 `#6366f1` 出现 | **63 次** | 唯一被「复用」的令牌，但仍是字面量复制 |
| `fontSize` 取值 | **11 种**（9/10/11/12/13/14/15/16/17/18/20） | 没有字阶；9–11px 共 **31 处**，低于可读下限 |
| `borderRadius` 取值 | **13 种**（2/3/4/6/8/10/12/13/14/20/22/26/28） | 同一个「卡片」在三个页面有 10/12 两种圆角 |
| 无障碍标注（`accessibilityLabel`/`accessibilityRole`） | **4 处**（全在弹层关闭按钮上） | 图标按钮基本无朗读信息 |
| 硬编码百分比弹层高度 | 3 处（82% / 78% / 62%） | 小屏/大字体下排版不可控 |
| 重复的分类中文表 | `CATEGORY_LABELS` **4 份**、`PLATFORM_LABELS` **2 份**、`STATUS_META` **2 份** | 改一处容易漏掉其余，显示会漂移 |

### 1.1 WCAG 对比度实测（AA 正文要求 ≥ 4.5:1）

| 用在哪 | 前景 / 背景 | 实测 | 判定 |
| --- | --- | --- | --- |
| 空态副文案 12px | `#9ca3af` / `#f9fafb` | **2.43:1** | ✗ |
| 空态提示 12px | `#d1d5db` / `#f9fafb` | **1.41:1** | ✗（几乎不可见） |
| 卡片次要信息 11px | `#9ca3af` / `#ffffff` | **2.54:1** | ✗ |
| 正文灰 12–13px | `#6b7280` / `#ffffff` | 4.83:1 | ✓（这是可用下限） |
| 主按钮白字 14–15px | `#ffffff` / `#6366f1` | **4.47:1** | ✗（差 0.03） |
| 标签 chip 13px | `#6366f1` / `#eef2ff` | **3.99:1** | ✗ |
| 危险按钮白字 | `#ffffff` / `#ef4444` | **3.76:1** | ✗ |
| 成功角标白字 10px | `#ffffff` / `#16a34a` | **3.30:1** | ✗ |
| 测试连接按钮白字 | `#ffffff` / `#8b5cf6` | **4.23:1** | ✗ |
| 对照：indigo-600 | `#4f46e5` / `#ffffff` | 6.29:1 | ✓ |

> 结论：当前主色 `#6366f1` 作为**按钮底色**勉强擦线、作为**浅底上的文字**不合格；`#9ca3af` / `#d1d5db` 大量用于正文与提示，属于「看得见但费劲」的区间。

---

## 2. 问题清单

### P0 — 影响可用性 / 正确性（必须先修）

#### P0-1 素材库没有加载态、也没有错误态，断网时显示「还没有素材」
- 位置：`mobile/app/(tabs)/index.tsx:285-311`、`mobile/hooks/useInspirations.ts:66-80`
- 现象：`FlatList` 的 `ListEmptyComponent` 在 `items=[]` 时立即渲染；首次请求进行中、以及请求失败（store 里只 `console.error`，见 `useInspirations.ts:74-75`）时，用户看到的都是「还没有素材 / 去采集或上传一些穿搭图片吧」。
- 影响：后端没启动、Wi-Fi 换了网段（这是本项目的常见现场）时会误判成「库是空的」，进而重复采集。
- 改法：store 增加 `error: string | null`；列表按 `loading && items.length===0` → 骨架屏、`error && items.length===0` → 错误态（图标 + 文案 + 「重试」）、否则空态；三态组件统一（见 §3.5）。

#### P0-2 人物搜索每敲一个字就发一次请求，并把整页替换成 spinner
- 位置：`mobile/app/persons.tsx:57-85`
- 现象：`load` 的 `useCallback` 依赖 `[kind, search]`，`useEffect(..., [load])` 在每次 `onChangeText` 后重跑；同时 `nextPage===1` 会 `setLoading(true)`，把列表卸载成整屏 `ActivityIndicator`。
- 影响：输入「穿搭博主」6 个字 = 6 次请求 + 6 次白屏闪烁，弱网下还会串行堆积；这是手机上最刺眼的交互缺陷之一。
- 改法：输入与请求解耦——`searchInput` 本地 state + 300ms 防抖后再改 `query`；只有首屏/切换 Tab 才用整屏 loading，后续查询用列表内联 loading，不清空旧结果。

#### P0-3 冷启动重复拉取第一页
- 位置：`mobile/app/_layout.tsx:17-20`（`init()` 内部已 `fetchInspirations`）与 `mobile/app/(tabs)/index.tsx:76-78`（挂载再拉一次）
- 影响：两次请求、两次列表刷新；弱网下表现为「先空后闪」。
- 改法：二选一——`init()` 只负责恢复地址，或素材库挂载时不再主动拉（由 `init` 触发首次加载）。

#### P0-4 关键文字对比度不足（见 §1.1）
- 位置：`#9ca3af` / `#d1d5db` 遍布空态、meta、hint；`#6366f1` 上白字（主按钮、chip、标签）
- 改法：按 §3.1 换令牌——正文最低 `#6b7280`；主色换 `#4f46e5`；危险色换 `#dc2626`；`#9ca3af` 仅用于图标与装饰，不承载正文。

#### P0-5 触控目标低于平台最小值
- 收藏按钮 26×26 / 28×28（`index.tsx:390-400`、`search.tsx:468-478`）
- 采集移除按钮 20×20（`capture.tsx:272-282`）
- 排序按钮无 `hitSlop`（`FilterBar.tsx:64-73`）
- iOS HIG 44pt / Material 48dp。卡片上的收藏按钮还紧贴图片边缘，误触会直接改变收藏状态。
- 改法：所有图标按钮容器 ≥44×44，图标保持 20/22；卡片角标按钮增加 `hitSlop={12}` 或外移 4px。

#### P0-6 卡片文字压在图上不可读，角标互相重叠
- 位置：`mobile/app/(tabs)/index.tsx:363-413`
- 现象：标签 9px + `rgba(0,0,0,0.45)` 圆角块；无渐变遮罩，浅色照片上几乎看不见；`cardTags`（bottom 6，left/right 6）与 `videoBadge`（bottom 6，right 6）在同一区域，3 个标签换行时与「视频」角标叠在一起。
- 改法：底部加 48–64px 高的黑色渐变遮罩（新增 `expo-linear-gradient` 或在图片下方垫半透明条），文字升到 11px/500；视频角标移到左上与来源角标合并为一行，或放在图片右下但给标签行预留 `paddingRight: 56`。

#### P0-7 搜索结果列表吞掉首次点击
- 位置：`mobile/app/(tabs)/search.tsx:339-358`
- 现象：结果 `FlatList` 未设 `keyboardShouldPersistTaps`，键盘未收起时点卡片，第一下只收键盘、不进入详情。
- 改法：`keyboardShouldPersistTaps="handled"` + `keyboardDismissMode="on-drag"`；搜索栏加 `blurOnSubmit`。

#### P0-8 详情大图固定 `width × 1.25` + `contain`，横图出现大片灰边
- 位置：`mobile/app/detail/[id].tsx:380-385`
- 现象：所有图片都塞进 4:5 容器，`resizeMode: contain` 导致横图上下各空一大块 `#f3f4f6`；详情页是全白背景，灰块非常显眼。
- 改法：图片容器按真实比例计算（`Image.getSize` 结果缓存到内存 Map，或后端补宽高字段）；上限 `maxHeight: 屏高 × 0.72`；letterbox 背景用素材自带的 `dominant_colors`（`Inspiration.dominant_colors`，JSON 数组字符串，取首个颜色）而不是死灰色，加载完成后淡入。

#### P0-9 竖屏视频被塞进 16:9 容器
- 位置：`mobile/components/VideoPlayer.tsx:72`
- 现象：抖音/小红书素材绝大多数是 9:16；`aspectRatio: 16/9` + `contentFit="contain"` 后视频只剩中间一条，上下全黑。同时封面用 `resizeMode="cover"` 裁切，与播放时的 contain 不一致，点播放会「跳一下」。
- 改法：容器默认 3:4（或按 poster 尺寸比例），背景用封面放大模糊（`blurRadius`）铺底；封面与视频统一 `contain`。

#### P0-10 设置页两个同级主按钮 + 链接卡嵌套
- 位置：`mobile/app/(tabs)/settings.tsx:99-127`、`211-220`
- 现象：「测试连接」（紫 `#8b5cf6`）与「保存并刷新」（靛 `#6366f1`）同尺寸、同位置、同为实心主按钮，用户不知道哪个是主操作；4 个入口卡是白色卡叠在白色卡里（`linkCard` 在 `card` 内部），只靠 12px `marginTop` 分隔，看起来像渲染错误。
- 改法：主操作唯一——「保存」实心主按钮；「测试连接」改为文字按钮/描边按钮，测试结果用行内状态（图标 + 文案）而不是 Alert；入口改成一张「分组列表」卡（分组标题 + 行 + 分隔线），不再嵌套白卡。

### P1 — 一致性与设计系统（决定「看起来是否专业」）

#### P1-1 没有设计令牌
- 24 个文件 377 处颜色、11 种字号、13 种圆角；同一个灰底 `#f9fafb`/`#f3f4f6`/`#eef2ff` 混用；间距 3/4/6/8/10/12/14/16/20/24/40 无阶梯。
- 后果：新增页面只能「照着抄一个附近文件」，抄错就出现 10 与 12 的圆角、9 与 10 的字号这种细碎不一致。
- 改法：新增 `mobile/constants/theme.ts`（见 §3），所有样式只允许引用令牌，禁止再写字面量颜色。

> **注（规则 8）**：`mobile/constants/` 是本次新增目录。按 CLAUDE.md 核心规则第 8 条，落地前需用户同意，并在「项目结构」一节登记。若不同意新增目录，退化为 `mobile/utils/theme.ts`（`utils/` 已存在）。

#### P1-2 三套页头并存
| 页面 | 页头形态 |
| --- | --- |
| 素材库 | 自绘顶栏（`index.tsx:266-276`，`insets.top + 8`） |
| 搜索 / 采集 / 设置 | 原生 Tab header（标题 17pt 系统字重） |
| 详情 / 任务 / 合集 / 人物 / 标签 / 出图 | 原生 Stack header |
- 后果：切 Tab 时标题的基线、字重、左右边距都在跳；搜索页同时有 header「搜索」和页内搜索栏，语义重复。
- 改法：**Tab 内四个页面统一自绘页头**（`headerShown: false` + `ScreenTitle` 组件：22/28/600，左右 16），Stack 页继续用原生 header（保留系统返回手势与返回键）。这样标题字号进入设计系统，跨页面一致。

#### P1-3 同一个「素材卡片」三种规格
| 页面 | 比例 | 圆角 | 角标内边距 | 信息层 |
| --- | --- | --- | --- | --- |
| 素材库 `index.tsx` | 0.75（3:4） | 10 | 6 | 标签 + 来源 + 收藏 + 视频 |
| 搜索 `search.tsx` | 2/3 | 12 | 8 | 只有来源 + 收藏 |
| 合集详情 / 人物作品 | 0.75 | 10 | — | 无 |
| 合集封面 | 1:1 | 12 | — | — |
- 改法：抽 `MediaCard`（见 §3.5），比例由 props 决定（默认 3:4，合集封面 1:1，生成候选图 1:1）；圆角、角标、遮罩、收藏按钮全部由组件内部决定。搜索结果也显示标签（与素材库同一套信息层）。

#### P1-4 三个「长得一样、含义不同」的胶囊
- 素材库筛选（`FilterBar.tsx:90-98`）、搜索模式（`search.tsx:391-394`）、人物 Tab（`persons.tsx:212-221`）都是 `#f3f4f6` 底 + 选中变 `#6366f1` 实心。
- 后果：用户无法从视觉上区分「这是筛选条件」还是「这是页面切换」；人物页的 Tab 更像一个筛选器。
- 改法：定义两种胶囊变体——`Chip`（筛选/模式：浅底 + 选中主色描边/浅主色底）与 `SegmentedTab`（页面切换：下划线或分段控件）。人物页改用 `SegmentedTab`。

#### P1-5 空 / 错 / 载三态没有统一组件，且错误被伪装成空态
- 合集：`{error || '还没有合集'}`（`collections.tsx:100`）
- 人物：`{error || (kind === 'blogger' ? ...)}`（`persons.tsx:195-197`）
- 出图：`{error || '还没有出图记录'}`（`generate.tsx:149`）
- 任务：错误与空态混在一行（`tasks.tsx:102-107`）
- 详情：错误只有一行居中文字，没有重试（`detail/[id].tsx:221-227`）
- 后果：断网时用户以为「本来就没有内容」，永远等不到重试入口。
- 改法：`EmptyState`（图标 56、标题 15、说明 13、可选主按钮）与 `ErrorState`（图标、标题、说明、重试按钮）分开；所有分页列表统一支持「下拉重试」。

#### P1-6 加载形态不统一
- 整屏 spinner：详情、合集、合集详情、人物、人物作品、任务、出图、出图详情、标签
- 无加载态：素材库
- 内联 spinner：搜索
- 文案暴露内部耗时：「正在加载标签库…（2 万+ 个，首次约需 8 秒）」（`tags.tsx:133`）
- 改法：首屏一律骨架屏（网格 6–8 块 / 列表 5 行），翻页用底部小 spinner；不向用户解释「为什么慢」，改用骨架占位。

#### P1-7 排序不可发现
- 位置：`FilterBar.tsx:64-73`
- 现象：点一次「最新」变「最早」，再点「评分」「随机」「最新」。要回到「最新」最多点 4 次，且没有菜单提示还有哪些选项。
- 改法：点开底部弹层单选（带勾选），当前项高亮；排序按钮显示 `排序：最新` + 下箭头。

#### P1-8 移除标签无确认、无撤销
- 位置：`TagEditor.tsx:224`（点已关联行直接 `onRemove` 调接口）、`detail/[id].tsx:180-190`
- 影响：详情页标签往往成组出现，误触一下就没有了，且没有撤销。
- 改法：点击后先本地标灰 + 3 秒撤销条（`Snackbar`），超时才提交；或在弹层内标记删除，点「保存」统一提交（与新增同一提交语义）。

#### P1-9 底部弹层缺安全区、遮罩不可点、键盘遮挡
- 位置：`TagEditor.tsx:269-277`、`TagFilterSheet.tsx:169-177`、`CollectionPicker.tsx:116-124`
- 现象：`paddingBottom: 10` 写死；`backdrop` 是 `View` 不是 `Pressable`，点空白关不掉；高度写死 82%/78%/62%；搜索输入聚焦后底部「保存/确定」可能被键盘盖住。
- 改法：抽 `BottomSheet`：顶部拖动条、`paddingBottom: insets.bottom + 12`、`maxHeight: 88%` 且内容自适应、`Pressable` 遮罩关闭、`KeyboardAvoidingView` 包裹页脚。

#### P1-10 重复的常量表
- `CATEGORY_LABELS`：`detail/[id].tsx:40`、`tags.tsx:21`、`TagEditor.tsx:25`、`TagFilterSheet.tsx:22`
- `PLATFORM_LABELS`：`persons.tsx:27`、`person/[id].tsx:28`
- `STATUS_META`：`generate.tsx:25`、`TaskRow.tsx:34`（生成状态与任务状态字段不同，可保留两份，但颜色/文案令牌必须共用）
- 改法：合并到 `mobile/constants/labels.ts`，与 `utils/sourceLabel.ts` 同级；以后新增分类只改一处。

#### P1-11 首页顶栏的「设置」与底部设置 Tab 重复
- 位置：`index.tsx:272-274`；`(tabs)/_layout.tsx:58-68` 的注释说明设置做成 Tab 的原因是「用户找不到」。
- 现在两个入口都在，顶部齿轮反而让标题区拥挤。
- 改法：移除首页右上齿轮，只保留「合集」；若需要「选择」入口，正好用它替换。

### P2 — 体验提升（可选，按需排期）

- **P2-1 图片加载体验**：目前全部是 RN `Image`，无淡入、无内存缓存策略、无失败占位；相册类应用滚动时会看到灰块闪现。建议引入 `expo-image`（SDK 52 对应 ~2.0），配 `transition={150}`、`cachePolicy="memory-disk"`、`contentFit` 与占位色（`dominant_colors`）。
- **P2-2 骨架屏**：与 P1-6 一起做，交付 `SkeletonGrid` / `SkeletonList`。
- **P2-3 长按多选不可发现**：没有任何提示。建议空态/首屏顶部加一次性提示「长按可多选」，或在页头放「选择」按钮。
- **P2-4 采集队列细节**：已完成项无法一键清空；失败项没有单项重试（错误文案 9px 挤在缩略图底部，`capture.tsx:283`）；成功弹窗的「继续上传」没有 `onPress`（`capture.tsx:131-135`），点了只是关闭。
- **P2-5 搜索页初始态空白**：没有最近搜索、热门标签或用法提示。建议首屏展示「最近搜索」+「常用标签」两组 chip。
- **P2-6 深色模式**：`app.json` 固定 `userInterfaceStyle: "light"`。相册/看图的场景深色收益明显，但需要完整令牌化后才值得做（先把 §3 落地）。
- **P2-7 触觉与动效**：收藏、多选、上传完成加 `expo-haptics`；选中态用 `LayoutAnimation` 过渡。属于锦上添花。
- **P2-8 无障碍**：全仓仅 4 处 `accessibilityLabel`；图标按钮（收藏、关闭、移除、返回）都没有朗读文案，卡片没有 `accessibilityRole="button"`。建议组件层统一补齐。
- **P2-9 详情页「删除」紧挨「收藏」**：同一操作栏放破坏性操作，误触风险高。建议把「删除」收进「更多」弹层，或在两者之间加分隔。
- **P2-10 图片比例信息缺失**：`Inspiration` 无宽高字段（`services/api.ts:130-145`），无法做真正的瀑布流。若要瀑布流，需后端补 `width/height`（属于契约变更，不在本次范围）。

---

## 3. 目标设计规范

### 3.1 颜色令牌

| 令牌 | 值 | 用途 | 对比度（相对白） |
| --- | --- | --- | --- |
| `brand.600` | `#4F46E5` | 主按钮、可点文字、选中态 | 6.29:1 ✓ |
| `brand.700` | `#4338CA` | 按下态 | — |
| `brand.50` | `#EEF2FF` | 浅主色底（chip、tag） | 与 `brand.600` 搭配 ≥ 4.5 |
| `text.primary` | `#111827` | 标题 | 16.1:1 |
| `text.secondary` | `#4B5563` | 正文/列表副标题 | 7.5:1 |
| `text.tertiary` | `#6B7280` | 次要说明（**正文下限**） | 4.83:1 ✓ |
| `text.disabled` | `#9CA3AF` | **仅图标/装饰**，禁止承载正文 | 2.54:1 ✗ |
| `border` | `#E5E7EB` | 输入框、分隔 | — |
| `divider` | `#F1F2F4` | 列表分隔（装饰） | — |
| `bg.page` | `#F7F8FA` | 页面底 | — |
| `bg.surface` | `#FFFFFF` | 卡片/弹层 | — |
| `danger.600` | `#DC2626` | 危险按钮、删除文字 | 4.83:1 ✓ |
| `success.700` | `#15803D` | 成功状态文字 | 5.01:1 ✓ |
| `warning.700` | `#B45309` | 排队/等待文字 | 4.9:1 ✓ |
| `overlay.scrim` | `rgba(17,24,39,0.55)` | 图上文字底 | — |

图片上的文字：**必须** 有底部渐变（`transparent → rgba(17,24,39,0.7)`，高 56），标签文字 11px/500 白色；禁止直接把文字压在原图上。

### 3.2 字体阶梯

| 令牌 | size / lineHeight | weight | 用途 |
| --- | --- | --- | --- |
| `display` | 22 / 28 | 600 | 页面标题（自绘页头） |
| `title` | 17 / 24 | 600 | 区块标题、弹层标题 |
| `subtitle` | 15 / 22 | 600 | 卡片标题、列表主文本 |
| `body` | 15 / 22 | 400 | 正文、输入框 |
| `bodySm` | 13 / 19 | 400 | 列表次要信息、标签 chip |
| `caption` | 12 / 17 | 400 | 说明、meta |
| `micro` | 11 / 15 | 500 | 角标、图片上的文字（**下限**） |

规则：
- 删除 9px / 10px 字号（当前 6 处）。
- 所有 `Text` 保持默认 `allowFontScaling`，容器不写死高度，避免系统大字号下裁切；图标除外。
- 数字与时间使用 `fontVariant: ['tabular-nums']`（任务进度、数量）。

### 3.3 间距 / 圆角 / 描边 / 阴影

- 间距阶梯：`4 / 8 / 12 / 16 / 20 / 24 / 32`。页面左右内边距 16（网格页 12）；卡片内边距 12；列表行高 ≥ 56。
- 圆角：`badge 6`、`button/input 10`、`card 14`、`sheet 20`（顶部）、`pill 999`。
- 描边：1px `border`；不再用 `#f3f4f6` 当可见分隔线（当前对比 1.1:1，等于没有）。
- 阴影：默认不用；用 1px 边框 + 白底分层。仅 Toast/Snackbar 与浮层允许阴影。

### 3.4 图标与触控

- 图标尺寸只用 16 / 20 / 24 / 32（当前有 10/11/12/14/15/18/22/26/28/64/72）。
- 图标按钮的**点击容器** ≥ 44×44（视觉图标可小，容器不可小）。
- 卡片整体可点；卡内独立按钮必须 `hitSlop` 或独立 44px 区域，且与图片边缘至少 8px。

### 3.5 组件清单（新增）

| 组件 | 职责 | 替换现状 |
| --- | --- | --- |
| `ui/AppText` | 按 §3.2 变体渲染文字 | 各页散落的内联 `fontSize` |
| `ui/Button` | primary / secondary / ghost / danger，含 loading、disabled | 设置页两个主按钮、各处 `saveBtn` |
| `ui/IconButton` | 44 触控区 + 图标 | 收藏、关闭、移除、返回 |
| `ui/Chip` | filter / mode 两种变体 | FilterBar、搜索模式、搜索已选标签 |
| `ui/SegmentedTab` | 页面级切换（人物 Tab） | persons.tsx 的胶囊 Tab |
| `ui/MediaCard` | 图片卡：比例、圆角、渐变遮罩、角标、收藏、多选态 | index/search/collection/person/generate 的卡片 |
| `ui/ScreenHeader` | 22/28 标题 + 右侧操作 | 素材库顶栏；搜索/采集/设置的原生 header |
| `ui/BottomSheet` | 拖动条、安全区、遮罩关闭、键盘避让 | TagEditor / TagFilterSheet / CollectionPicker |
| `ui/EmptyState` | 图标 + 标题 + 说明 + 可选按钮 | 各页空态 |
| `ui/ErrorState` | 同上 + 重试 | 与被伪装成空态的错误 |
| `ui/Skeleton` | 网格 / 列表骨架 | 整屏 spinner |
| `ui/Badge` | 状态/来源/视频角标 | 各处 `cardBadge`、`importedBadge` |
| `ui/ListRow` | 左图标 + 主文本 + 副文本 + 右箭头，带分隔线 | 设置入口、人物行、合集行、任务行 |
| `ui/Snackbar` | 底部轻提示 + 撤销 | 标签移除撤销、收藏反馈 |

> 组件目录 `mobile/components/ui/` 同样是**新目录**，落地前需按规则 8 登记。

---

## 4. 页面级改造方案

### 4.1 导航骨架

```
┌─────────────────────────────┐
│ 素材库              合集 选择 │  ← 自绘页头（22/28/600），无齿轮
├─────────────────────────────┤
│ [全部][收藏][已标注][未标注] │  ← Chip（横滑）
│                    排序：最新 ▾│  ← 点开 BottomSheet 单选
├─────────────────────────────┤
│ ┌───────┐ ┌───────┐         │
│ │ 图    │ │ 图    │         │  3:4，圆角 14
│ │ 渐变遮罩│ │       │         │  标签 11px 白字，最多 2 个 +N
│ └───────┘ └───────┘         │
├─────────────────────────────┤
│  素材库   搜索   采集   设置  │  ← Tab 高 52 + insets.bottom
└─────────────────────────────┘
```

- Tab 栏：`height: 52 + insets.bottom`、`paddingBottom: insets.bottom`、`paddingTop: 6`、标签 12px；图标 24。
- 素材库页头只保留「合集」与「选择」（进入多选）；设置从底部 Tab 进入。
- 搜索/采集/设置统一自绘页头，`headerShown: false`。

### 4.2 素材库

1. 三态：骨架网格（8 块）→ 数据 / 错误（重试）/ 空态（去采集）。
2. 卡片：`MediaCard`，3:4，圆角 14；底部渐变 + 标签（最多 2 个，`+N`）；左上来源角标、右上收藏（44 触控区）、左下视频角标（与标签分行，不重叠）。
3. 多选：长按进入；选中态 = 右上角实心勾选圆点 + 图片 15% 主色遮罩 + 2px 主色描边（比现在 35% 遮罩更不遮内容）；页头显示「已选 N 张 / 取消」。
4. 多选栏：底部固定，`paddingBottom: insets.bottom + 8`；「收藏 / 加合集 / 移入垃圾桶」三项等宽，删除项红色文字 + 图标。
5. 排序：底部弹层单选。
6. 空态文案按筛选条件区分（已有逻辑，保留）并加主按钮「去采集」。

### 4.3 详情页

```
┌─────────────────────────────┐
│ ← 素材详情                  │  ← 原生 header
├─────────────────────────────┤
│                             │
│        主图（按真实比例）      │  横图不再有灰边；letterbox 用主色
│                      全屏 ⤢  │
├─────────────────────────────┤
│  ♡收藏   🏷编辑标签  🔗原链接  🗑更多│  ← 删除收进「更多」
├─────────────────────────────┤
│ 来源   小红书                │  ← 13px 标签 / 15px 值，行高 22
│ 作者   @xxx                  │
│ 时间   2026-10-30            │
├─────────────────────────────┤
│ 标签                   编辑  │
│ 风格  [法式][通勤]           │  ← chip 13px，主色浅底
│ 颜色  [米白]                 │
├─────────────────────────────┤
│ 相似素材 ────────────────→   │
└─────────────────────────────┘
```

- 图片：`Image.getSize` 缓存比例；`maxHeight = 屏高 × 0.72`；加载中用 `dominant_colors` 首色做底；加载完 `fade`。
- 视频：容器按 poster 比例（默认 3:4），封面与视频都 `contain`。
- 错误态：图标 + 「加载失败」+ 「重试」，不再只显示一行灰字。
- 标签移除：改为底部 Snackbar 撤销（3 秒）。

### 4.4 搜索页

```
┌─────────────────────────────┐
│ 搜索                         │
│ ┌─────────────────────────┐ │
│ │ 🔍 搜标签名/作者/文件名  搜索│ │  ← 输入框内嵌搜索按钮
│ └─────────────────────────┘ │
│ [关键词 | 语义]              │  ← SegmentedTab
│ [🏷 标签 (2)] [🖼 以图搜图]   │  ← Chip；语义模式禁用而非隐藏
├─────────────────────────────┤
│ 最近搜索  法式 / 通勤 / 白裙  │  ← 初始态
└─────────────────────────────┘
```

- 初始态不再空白：最近搜索 + 常用标签。
- 语义模式：标签 chip 置灰并提示「语义检索不支持标签筛选」，而不是静默隐藏但保留已选标签（当前 `selectedTags` 在语义模式下仍显示、却被忽略，见 `search.tsx:97-124` 与 `310-323`）。
- 结果列表：`keyboardShouldPersistTaps="handled"`、`keyboardDismissMode="on-drag"`；卡片与素材库同一规格并显示标签。
- 结果计数吸顶；无结果态给「清除标签 / 换个关键词」按钮。
- 错误态：重试。

### 4.5 采集页

- 空态：居中主按钮「从相册选择」+ 次按钮「拍照」，底部操作栏保留。
- 网格：`flex: 1`（修复 `flex: 1/3`，见 `capture.tsx:252`）、间距 4、比例 3:4（不再 1:1 裁切人像）。
- 每张：上传中进度环 + 百分比；成功绿勾；失败红边 + 感叹号（**不在缩略图上写 9px 错误正文**），点开显示错误详情与「重试」。
- 顶部/底部：`已选 3 · 已完成 2 · 失败 1`，提供「清空已完成」「全部重试」。
- 上传中：总进度条 + 「取消」。
- 成功弹窗：「查看任务」/「完成」，去掉无动作的「继续上传」。

### 4.6 设置页

```
┌─────────────────────────────┐
│ 设置                         │
├─────────────────────────────┤
│ 服务连接                     │
│ ┌─────────────────────────┐ │
│ │ 后端地址  http://...      │ │
│ │ [测试连接]  状态：✓ 已连接 │ │  ← 行内结果，不弹 Alert
│ │ [        保存        ]   │ │  ← 唯一主按钮
│ └─────────────────────────┘ │
│ 浏览                         │
│ ┌─────────────────────────┐ │
│ │ ⚡ 后台任务            › │ │
│ │ 👤 人物                › │ │
│ │ 🏷 标签管理            › │ │
│ │ ✨ 出图记录            › │ │
│ └─────────────────────────┘ │
│ 关于 · v0.2.0 (build)        │
└─────────────────────────────┘
```

- 主操作唯一；测试结果行内展示（成功绿、失败红 + 原因）。
- 入口合并为一张分组列表卡，行间 1px 分隔。
- 增加版本号（从 `app.json` 读，避免手工写死）。

### 4.7 列表类页面（合集 / 人物 / 任务 / 出图 / 标签）

统一：页头 22/28；列表行 56 高、15px 主文本、12px 副文本；卡片圆角 14；错误/空/载三态；下拉刷新统一 `colors={['#4F46E5']}`（Android 需 `colors`，`tintColor` 只在 iOS 生效）。

- 合集：封面 1:1、圆角 14；「智能合集」用 `Badge` 而不是普通灰字。
- 人物：Tab 改 `SegmentedTab`；搜索防抖（P0-2）；行内平台标签用中文。
- 任务：状态用 `Badge`；自动刷新时在标题旁显示 2 秒脉冲点（说明「正在自动刷新」），而不是静默每 3 秒重绘。
- 出图：状态色改用令牌（当前 `#f59e0b`/`#6366f1`/`#16a34a`/`#ef4444`）；时间列不换行。
- 标签：加载改骨架行；移除「首次约需 8 秒」的技术文案。

---

## 5. 实施计划

| 阶段 | 内容 | 主要文件 | 预估 |
| --- | --- | --- | --- |
| **阶段 0：地基** | `theme.ts`（颜色/字阶/间距/圆角）、`labels.ts`（合并 4 份分类表 + 平台表）、`ui/AppText`、`ui/Button`、`ui/IconButton`、`ui/EmptyState`、`ui/ErrorState`、`ui/BottomSheet` | `mobile/constants/*`（新）、`mobile/components/ui/*`（新） | 0.5 人日 |
| **阶段 1：P0 修复** | 素材库三态 + store error；人物搜索防抖；冷启动双请求；对比度替换；触控目标；卡片遮罩；键盘首击；详情图片比例；视频比例；设置页主次按钮 | `index.tsx`、`persons.tsx`、`useInspirations.ts`、`search.tsx`、`detail/[id].tsx`、`VideoPlayer.tsx`、`settings.tsx` | 1.5 人日 |
| **阶段 2：统一** | 页头统一、`MediaCard` 替换 5 处卡片、`Chip`/`SegmentedTab`、排序弹层、三态全量铺开、列表页统一样式、去重常量 | 全部 13 个页面 + 10 个组件 | 1.5 人日 |
| **阶段 3：视觉细节** | 渐变遮罩、角标、进度、Snackbar 撤销、采集队列细节、搜索初始态 | 相关页面 | 0.5 人日 |
| **阶段 4（可选）** | `expo-image`、骨架屏、深色模式、无障碍、触觉反馈 | 全局 | 1–2 人日 |

> 总计 P0–P2 约 **4 人日**；只做阶段 0–1 约 **2 人日**，可消除全部「明显难用」的问题。
> 阶段 0 与阶段 1 建议合并成一次提交（同一功能域），避免历史碎片化（CLAUDE.md 提交粒度约定第 1 条）。

---

## 6. 验证与验收清单

**功能**
- [ ] 后端关闭 / 换错 Wi-Fi 时：素材库、合集、人物、任务、出图、标签都显示「加载失败 + 重试」，不再显示「还没有素材」。
- [ ] 人物搜索输入 6 个字只发 1 次请求；列表不闪白。
- [ ] 冷启动素材库只发 1 次第一页请求。
- [ ] 搜索结果键盘未收起时，点卡片一次即进入详情。
- [ ] 横图详情页无大面积灰色 letterbox；竖屏视频占满主要可视区。
- [ ] 标签移除可撤销/可确认。

**视觉**
- [ ] 全仓 `grep -r "#[0-9a-fA-F]\{6\}" mobile/app mobile/components` 只剩 `constants/theme.ts`（与 app.json 的图标色）。
- [ ] 字号只剩 11/12/13/15/17/22 六档；无 9/10px。
- [ ] 同类卡片圆角、比例、角标位置一致。
- [ ] 所有正文/按钮文字对比度 ≥ 4.5:1（用 §1.1 的脚本复测）。
- [ ] 所有图标按钮触控区 ≥ 44×44。

**适配**
- [ ] iPhone 刘海/灵动岛 + 底部 Home 条、Android 三键导航/手势导航：弹层页脚、Tab 栏、图片查看器关闭按钮均不被遮挡。
- [ ] 系统字体放大到 1.3× 后，Tab 标签、按钮、弹层页脚不裁切。
- [ ] 小屏（360×640）与大屏（430×932）下，采集操作栏与搜索条件行不换行错位。

**工程**
- [ ] `cd mobile && npm run type-check` 通过。
- [ ] `cd mobile && npm test` 通过；改过的页面补渲染用例（含 `test-utils/noBareText` 裸字符串检查）。
- [ ] 新增 `ui/*` 组件各有一条渲染用例。

---

## 7. 边界与不做的事

1. **不迁移 NativeWind**。CLAUDE.md「代码风格 → React Native → 样式：NativeWind (Tailwind CSS)」与现状不符：`mobile/package.json` 没有 `nativewind` 依赖，全部页面用 `StyleSheet`。迁移会重写 20+ 个文件且收益只在写法上。建议本次落地 `theme.ts` 后，**同步修正 CLAUDE.md 该行**，统一为「StyleSheet + 设计令牌」，避免后来者按标准引入第二套样式体系。
2. **不引入 UI 组件库**（react-native-paper / tamagui 等）。页面只有 13 个，自建 14 个轻组件可控且不增加包体积与主题冲突。
3. **不改后端契约**（除可选补 `width/height` 字段）。图片比例优先用客户端 `Image.getSize` 缓存解决。
4. **不动业务逻辑**：本方案只改表现层与状态展示；分页、请求序号、软删除流程保持不变。
5. **新目录需登记**：`mobile/constants/`、`mobile/components/ui/` 属新增目录，按核心规则第 8 条须先征得同意并登记到 CLAUDE.md「项目结构」。
6. **服务启停由用户手动执行**：改造后需要重新构建/安装 APK 时，只提示用户执行，不自动跑构建或重启脚本。
7. **深色模式**放到阶段 4，且必须等令牌全部替换完成后再做；提前做会得到两套硬编码。

---

## 8. 附：问题 → 位置索引

| 编号 | 问题 | 位置 |
| --- | --- | --- |
| P0-1 | 素材库无加载/错误态 | `app/(tabs)/index.tsx:285-311`、`hooks/useInspirations.ts:66-80` |
| P0-2 | 人物搜索逐字请求 + 整屏闪烁 | `app/persons.tsx:57-85` |
| P0-3 | 冷启动双请求 | `app/_layout.tsx:17-20`、`app/(tabs)/index.tsx:76-78` |
| P0-4 | 对比度不足 | 见 §1.1 与各页 styles |
| P0-5 | 触控目标过小 | `index.tsx:390-400`、`search.tsx:468-478`、`capture.tsx:272-282`、`FilterBar.tsx:64-73` |
| P0-6 | 图上文字不可读/角标重叠 | `app/(tabs)/index.tsx:363-413` |
| P0-7 | 搜索列表吞首击 | `app/(tabs)/search.tsx:339-358` |
| P0-8 | 详情横图灰边 | `app/detail/[id].tsx:380-385` |
| P0-9 | 竖屏视频 16:9 容器 | `components/VideoPlayer.tsx:72` |
| P0-10 | 设置页主次不分/卡中卡 | `app/(tabs)/settings.tsx:99-127`、`211-220` |
| P1-1 | 无设计令牌 | 全仓（377 处颜色） |
| P1-2 | 三套页头 | `_layout.tsx:28-111`、`(tabs)/_layout.tsx:24-27`、`index.tsx:266-276` |
| P1-3 | 卡片三规格 | `index.tsx:355-361`、`search.tsx:451-457`、`collections.tsx:119` |
| P1-4 | 胶囊语义混淆 | `FilterBar.tsx:90-98`、`search.tsx:391-394`、`persons.tsx:212-221` |
| P1-5 | 错误伪装为空态 | `collections.tsx:100`、`persons.tsx:195-197`、`generate.tsx:149`、`tasks.tsx:102-107`、`detail/[id].tsx:221-227` |
| P1-6 | 加载形态不统一 | `tags.tsx:129-136` 等 9 处 |
| P1-7 | 排序循环点击 | `components/FilterBar.tsx:64-73` |
| P1-8 | 标签移除无撤销 | `components/TagEditor.tsx:224`、`app/detail/[id].tsx:180-190` |
| P1-9 | 弹层安全区/遮罩/键盘 | `TagEditor.tsx:269-277`、`TagFilterSheet.tsx:169-177`、`CollectionPicker.tsx:116-124` |
| P1-10 | 重复常量表 | `detail/[id].tsx:40`、`tags.tsx:21`、`TagEditor.tsx:25`、`TagFilterSheet.tsx:22`、`persons.tsx:27`、`person/[id].tsx:28` |
| P1-11 | 设置入口重复 | `index.tsx:272-274`、`(tabs)/_layout.tsx:58-68` |
| P2-1 | RN Image 无过渡/缓存 | 各页 `<Image>` |
| P2-4 | 采集队列细节 | `capture.tsx:131-135`、`283` |
| P2-8 | 无障碍缺失 | 全仓仅 4 处标注 |

---

## 9. 实际实现（2026-11-01）

> 以**最终代码为准**。与原方案的差异集中列在 §9.6，不保留与实现不符的设想。

### 9.1 结论

- 阶段 0–4 全部落地：设计令牌 + 14 个基础组件 + 三态体系 + 深色模式 + expo-image 加载体验。
- **P2-8 无障碍按用户决定不做**（现有 4 处 `accessibilityLabel` 原样保留；新组件顺带带了可读文案，但没做全量补齐）。
- **P2-10 瀑布流按 §7.3 不做**：需要后端补 `width/height` 契约，客户端用「真实比例图 + 3:4 网格」已解决灰边问题。
- 新增 3 个原生依赖（一次 `prebuild --clean`）：`expo-image ~2.0.7`、`expo-linear-gradient ~14.0.2`、`expo-haptics ~14.0.1`。

### 9.2 新增文件

| 路径 | 作用 |
| --- | --- |
| `mobile/constants/theme.ts` | 颜色 / 字阶 / 间距 / 圆角 / 图标尺寸 / 触控区令牌，亮色 + 暗色两套 |
| `mobile/constants/labels.ts` | 分类 / 平台 / 任务类型 / 任务与出图状态 / 排序 / 筛选文案（合并原 6 份重复表） |
| `mobile/hooks/useTheme.tsx` | `ThemeProvider`（跟随系统深浅色，可 `forcedMode` 强制）+ `useTheme` + `useStyles` |
| `mobile/hooks/useAspectRatio.ts` | 图片真实宽高比（`onLoad` 事件 + 内存缓存） |
| `mobile/components/ui/AppText.tsx` | 7 档字阶文字 |
| `mobile/components/ui/Button.tsx` | primary / secondary / ghost / danger + loading / disabled |
| `mobile/components/ui/IconButton.tsx` | 固定 44×44 触控区的图标按钮 |
| `mobile/components/ui/Chip.tsx` | 筛选/模式胶囊（选中浅主色底 + 主色描边） |
| `mobile/components/ui/SegmentedTab.tsx` | 分段控件（人物 Tab、搜索模式） |
| `mobile/components/ui/MediaCard.tsx` | 图片卡（比例、圆角 14、渐变遮罩、来源/视频角标、44 收藏、多选态） |
| `mobile/components/ui/ScreenHeader.tsx` | Tab 页自绘页头（22/28/600 + 安全区） |
| `mobile/components/ui/BottomSheet.tsx` | 底部弹层（遮罩可点关闭、安全区、键盘避让、maxHeight 88%） |
| `mobile/components/ui/EmptyState.tsx` / `ErrorState.tsx` | 空态 / 错误态（后者必带重试） |
| `mobile/components/ui/Skeleton.tsx` | `SkeletonGrid` / `SkeletonList` / `SkeletonBlock`（呼吸动画，测试环境不启动） |
| `mobile/components/ui/Badge.tsx` | 状态/来源角标（实心底 + 白字，11px 也过 4.5:1） |
| `mobile/components/ui/ListRow.tsx` | 列表行（56 高、1px 分隔） |
| `mobile/components/ui/Snackbar.tsx` | 底部轻提示（自动消失 + 操作按钮） |
| `mobile/components/SortSheet.tsx` | 排序单选弹层（P1-7） |
| `mobile/utils/imageAspect.ts` | 比例钳制（0.4–2.5）与缓存 |
| `mobile/utils/dominantColor.ts` | 从 `dominant_colors` 抠首个十六进制色（后端存的是带中文后缀的字符串） |
| `mobile/utils/haptics.ts` | 触觉反馈封装（异常全吞） |
| `mobile/utils/searchHistory.ts` | 最近搜索（去重、上限 10） |

### 9.3 令牌最终值

| 令牌 | 亮色 | 暗色 | 用途 |
| --- | --- | --- | --- |
| `brandFill` | #4F46E5 | #4F46E5 | 实心主按钮（白字 6.29:1） |
| `brandText` | #4F46E5 | #A5B4FC | 浅底上的可点文字/图标（8.9:1） |
| `brandSubtle` | #EEF2FF | #1E2235 | chip/标签底 |
| `textPrimary` | #111827 | #F3F4F6 | 标题 |
| `textSecondary` | #4B5563 | #C7CCD6 | 正文 |
| `textTertiary` | #6B7280 | #A0A7B4 | 次要说明（**正文下限**） |
| `textDisabled` | #9CA3AF | #6B7280 | 仅图标/装饰 |
| `bgPage` / `bgSurface` / `bgSubtle` | #F7F8FA / #FFFFFF / #F3F4F6 | #0F1115 / #171A21 / #1F232D | 页面 / 卡片 / 次级面 |
| `border` / `divider` | #E5E7EB / #F1F2F4 | #2C313C / #232833 | 描边 / 列表分隔 |
| `dangerFill` / `successFill` / `warningFill` | #DC2626 / #15803D / #B45309 | 同左 | 实心角标（白字均 ≥4.5:1） |
| `dangerText` / `successText` / `warningText` | #DC2626 / #15803D / #B45309 | #F87171 / #4ADE80 / #FBBF24 | 浅底状态文字 |
| `scrim` / `mediaGradientEnd` | rgba(17,24,39,.55) / rgba(17,24,39,.70) | rgba(0,0,0,.60) / rgba(0,0,0,.78) | 图上文字底 |

字阶：22/28、17/24、15/22（两档）、13/19、12/17、11/15；圆角：6/10/14/20/999；间距：4·8·12·16·20·24·32；图标：16/20/24/32；触控区 44。

### 9.4 页面改动落点

| 页面 | 关键改动 |
| --- | --- |
| `app/(tabs)/_layout.tsx` | 四页 `headerShown:false`；Tab 栏 52+安全区、标签 12px、图标 24；暗色跟随主题 |
| `app/_layout.tsx` | `ThemeProvider` 包裹；Stack header 跟主题；`init()` 只恢复地址（P0-3） |
| `app/(tabs)/index.tsx` | 三态 + 骨架 + 错误重试；`MediaCard`；排序弹层；「选择」进多选；去齿轮；多选态安全区 |
| `app/(tabs)/search.tsx` | 页头；输入框内嵌搜索按钮；`SegmentedTab`；语义模式禁用标签/以图；最近搜索 + 常用标签；`keyboardShouldPersistTaps`；错误/无结果态 |
| `app/(tabs)/capture.tsx` | 3:4 三列网格；失败项红边 + 点开详情；统计条改「已选/已完成/失败」；清空已完成 / 全部重试；总进度 + 取消；成功弹窗只留有效动作；移除按钮 44 |
| `app/(tabs)/settings.tsx` | 唯一主按钮「保存」；测试连接描边 + 行内结果；入口改分组列表卡；版本号读 `app.json` |
| `app/detail/[id].tsx` | 主图真实比例 + 主色 letterbox + 上限 72% 屏高；错误态重试；「更多」收删除（P2-9）；标签保存统一提交 + Snackbar |
| `app/persons.tsx` | 搜索 300ms 防抖 + 行内 loading（P0-2）；`SegmentedTab`；`ListRow`；错误/空态分离 |
| `app/person/[id].tsx`、`app/collection/[id].tsx` | `MediaCard` 网格 + 三态 |
| `app/collections.tsx` | 封面 1:1 + 「智能合集」Badge + 三态 |
| `app/tasks.tsx` | 状态 Badge；「每 3 秒自动刷新」可见指示；三态 |
| `app/generate.tsx`、`app/generate/[id].tsx` | 状态 Badge + 令牌色；时间不换行；候选图 1:1 `MediaCard` + 「已入库」角标；三态 |
| `app/tags.tsx` | 骨架行；删除「首次约需 8 秒」；改名弹层换 `BottomSheet`；分类名走字典 |
| `components/TagEditor.tsx` | 弹层内标记待增/待删 → 保存统一提交（P1-8）；`BottomSheet` |
| `components/TagFilterSheet.tsx`、`CollectionPicker.tsx` | 统一 `BottomSheet`（遮罩关闭/安全区/键盘） |
| `components/VideoPlayer.tsx` | 容器按封面比例（默认 3:4）+ 封面与视频统一 contain + 模糊封面铺底（P0-9） |
| `components/FilterBar.tsx` | Chip + 「排序：最新 ▾」按钮（打开弹层） |
| `components/SelectionBar.tsx` | 安全区 + 三项等宽 + 删除红 |
| `components/ImageViewer.tsx` | expo-image + 关闭按钮吃 `insets.top` |
| `components/SimilarList.tsx` | 横滑 `MediaCard` |
| `components/TaskRow.tsx` | Badge + 令牌；类型/状态名走字典 |
| `components/ErrorBoundary.tsx` | 令牌化（错误页固定亮色，见 §9.6） |

### 9.5 与方案的偏差（以代码为准）

| 方案 | 实际实现 | 原因 |
| --- | --- | --- |
| 图片比例用 `Image.getSize` 缓存（P0-8） | 图片 `onLoad` 事件读 `source.width/height` + 内存缓存（`useAspectRatio`） | RN 0.76 把 `Image.getSize` 改成 Promise 实现，jest-expo 的原生桩仍是回调式 → 单测里直接抛 `Cannot read properties of undefined (reading 'then')`；`onLoad` 不额外发请求、也不依赖原生桩 |
| 标签移除用「3 秒撤销条」（P1-8 两个选项之一） | 弹层内标记待删 → 点「保存」统一提交 | 一次保存 = 一次确认，语义与新增一致；不引入计时器与「已提交但还能撤销」的中间态 |
| 任务页「标题旁 2 秒脉冲点」（§4.7） | 列表顶部 `ActivityIndicator` + 文案「每 3 秒自动刷新，完成或取消后自动停止」 | 同样的可见性，少一套动画与计时器代码；原生 header 标题旁放脉冲点需要 `setOptions`，可读性收益不抵复杂度 |
| 深色模式放阶段 4 最后做（§7.7） | 阶段 0 就把令牌与 `useStyles` 做成分主题，阶段 4 只翻 `userInterfaceStyle` 开关 | 避免阶段 2/3 写完再回头把 24 个文件的 `StyleSheet.create` 全改成工厂函数（返工量更大） |
| 错误边界跟主题 | 错误页固定亮色令牌 | 边界挂在 `ThemeProvider` 外（要兜住 Provider 自身崩溃），拿不到暗色令牌；错误页要的是可读 |
| 阶段 4 才引入 expo-image（P2-1） | 新组件（`MediaCard`/`VideoPlayer`/`ImageViewer`）从第一天就用 expo-image，阶段 4 只替换剩余 `<Image>` | 新组件没有历史包袱，先写 RN Image 再换是纯返工 |

### 9.6 已实现但方案未列的点

- 排序弹层给每个选项 `testID`，并把「已选/未选」做成勾选图标（原来只有一个循环按钮）。
- 采集页失败项点开弹层显示**错误原因 + 重试这张**，不再把 9px 错误文案压在缩略图上。
- 详情页「更多」弹层额外给出「移入垃圾桶后可恢复」的说明。
- 保存标签成功后用 Snackbar 汇报「新增 N 个 / 移除 N 个」。

### 9.7 测试与门禁

| 项 | 结果 |
| --- | --- |
| 测试套件 | 18 → **24 个**（新增 `theme.tokens`、`ui.components`、`ui.mediaCard`、`screens.states`、`theme.dark`、`utils`；`TagEditor` 按新语义重写） |
| 用例数 | 150 → **243 个**，全绿 |
| `npm run type-check` | 0 错误 |
| 令牌强约束 | `theme.tokens.test.ts` 扫描 `app/**`+`components/**`：0 处十六进制字面量、0 处裸 `borderRadius: 数字`、字号只来自字阶；亮/暗两套主题 16 组文字配对全部 ≥ 4.5:1 |
| 裸字符串检查 | 新旧套件全部保留 `test-utils/noBareText` 断言 |

### 9.8 构建与真机验证

**构建链路**（新增 3 个原生模块，需一次 `prebuild --clean`）：

1. `npx expo install expo-image expo-linear-gradient expo-haptics`（装完核验 `expo-linking`/`expo-font`/`expo-asset`/`expo-router` 未被剪掉）；
2. `npx expo prebuild --platform android --clean` → 复核 `ACTION_SEND` 段数=1、`supportsPictureInPicture="true"`、`assets/fonts/Ionicons.ttf`、`usesCleartextTraffic="true"`；
3. 重打 `gradle.properties` 提速配方 → `MSYS_NO_PATHCONV=1 robocopy mobile C:\mb /E` → `./gradlew assembleRelease`（native 全量 3m09s，后续纯 JS 改动 40s）；
4. 产物 `穿搭素材库-0.8.0.apk`（72.6 MB / versionCode 33 / versionName 0.8.0），`adb install -r` 覆盖安装。

**逐页实测**（nova 7 Pro，1080×2340，系统字体 1.15×，Android 12）：

| 页面 | 结果 |
| --- | --- |
| 素材库 | 三态：冷启动断网先骨架 → 超时后「加载失败 + 重试」，恢复网络点重试即回列表；有数据时刷新失败只出红色行内提示、不清空列表；卡片渐变遮罩 + 2 个标签 + `+N`、来源角标、视频角标、收藏按钮均正常 |
| 搜索 | 分段控件、标签/以图搜图 chip、常用标签（8 个，按 `usage_count`）正常；点常用标签直接出结果（「找到 19161 条结果」），卡片标签折叠 `+27` |
| 采集 | 空态「从相册选择 / 拍照」+ 底部操作栏（拍照 / 相册多选 / 上传入库）在 360×640 下不换行 |
| 详情 | 竖屏视频按封面比例铺满、原生控件可播；图片按真实比例 + 主色 letterbox + 全屏角标；全屏查看器黑底、关闭按钮避开状态栏；无标签时给「暂无标签，点这里手动添加」；操作栏为 收藏 / 编辑标签 / 原链接 / 更多 |
| 标签编辑弹层 | 拖动条 + 标题 + 关闭、搜索框、`共 22873 个标签` 限额提示、保存按钮按「有待提交内容」置灰、页脚吃安全区 |
| 设置 | 唯一实心主按钮「保存」；「测试连接」为描边按钮，结果行内显示「✓ 连接成功」；浏览入口为一张分组列表卡；底部 `穿搭素材库 v0.8.0` |
| 合集 / 人物 / 任务 / 出图 / 标签 | 封面 1:1 + 「智能合集」角标；人物分段控件 + 56 高列表行；任务与出图状态为实心角标、日期单行；标签页首屏骨架 → 加载完成 |
| 深色模式 | 系统切深色后立即生效（无需重启）：页面/卡片/胶囊/Tab 栏/状态栏图标全部跟随，无白底白字 |

**适配三查**：小屏 360×640（`wm size 1080x1920` + density 480）、系统字体 1.3×（`font_scale 1.3`）、深色模式（`cmd uimode night yes`）——Tab 栏标签、采集操作栏、搜索条件行均不裁切，测完已还原（`wm size reset` / `font_scale 1.15` / `night no`）。

**验证中改掉的 3 个问题**（已并入 `fix(mobile): 真机验证发现的 3 处布局问题`）：

1. `MediaCard` 的占位底色 View 画在图片之后 → 所有缩略图被灰色底盖住（同级后画的在上层）。改为先占位、后图片；
2. Tab 栏固定 52 高在字体 1.15× 时标签下缘被裁 → 改 `56 + 安全区 + (fontScale-1)×24`；
3. 搜索页「关键词/语义」分段控件传了 `flex: 1`，在高度自适应的列容器里塌成 0 高度、与下面 chip 行重叠 → 去掉 `flex`。

`adb logcat` 全程无 `Text strings must be rendered within a <Text>`、无 JS 异常、无 ANR。

## 10. 复核记录（2026-12-16）

- 本文 §1「审查范围」的 13 个路由页面 + 12 个组件是 **0.8.0 当时**的规模；现在
  `mobile/app/**` 的路由页面与 `mobile/components/**` 都已更多（0.10.0 起加了 `scrape/f2`、
  `generate/new`、`generate/[id]` 等）。
- `mobile/hooks/useInspirations.ts` 在本文之后新增了评分筛选/排序（`7df3993`，0.9.0）与
  来源筛选含「AI 生成」（`63f5220`，0.10.0）等能力；审查结论（三态/骨架/空态/错误重试）
  仍然有效，但新增控件的样式与交互遵循本文的令牌与组件规范。
- 后续功能与能力边界一律以 [移动端](移动端.md) 的「能力表」为准。

