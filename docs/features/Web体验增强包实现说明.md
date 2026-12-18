# Web 体验增强包实现说明

> **状态**：现行（2026-12-18）。依据 `web/src/views/HomeView.vue`、
> `web/src/components/inspiration/MasonryGrid.vue`、`web/src/components/layout/AppLayout.vue`、
> `web/src/styles/arco-theme.css`、`web/src/utils/theme.ts` 与相关单测。

## 1. 范围与决策

本轮实现 TODO 的 1～3 项：主画廊键盘导航、深色模式、响应式断点统一；i18n 明确暂缓。

| 决策点 | 最终口径 |
| --- | --- |
| 侧栏折叠 | 维持 **1024px**（覆盖 iPad 横屏；脚本与 CSS 同值） |
| 宽度断点 | 统一四档：1024（外壳）/ 900（内容两栏）/ 767（手机）/ 600（窄屏微调）；`pointer: coarse`、`hover: none`、`prefers-reduced-motion` 保留为交互/动效能力断点 |
| 首页 Enter | 沿用现有卡片主操作：按全局「素材打开模式」打开详情/新标签；不新增首页灯箱 |
| 深色模式 | 三态菜单：浅色 / 深色 / 跟随系统；首次默认跟随系统，手动选择后持久化 |
| 快捷键帮助 | 支持按 `?` 打开说明弹层 |

## 2. 主画廊键盘导航

- `MasonryGrid` 新增 `keyboardNav` 开关、roving tabindex（仅当前活动卡片 `tabindex=0`，其余 `-1`）、焦点进入同步与卡片删除后的活动项回退。
- 视觉顺序以 `items` 行优先顺序计算，避免瀑布流 DOM 列优先导致方向键错位；↑/↓ 按当前列数移动。
- 快捷键：
  - `←/→` 上/下一张，`↑/↓` 上/下一排，`Home/End` 本页首尾；
  - `Enter` 沿用 `InspirationCard` 主链接行为；
  - `F` 收藏/取消收藏当前素材（复用 store 的 pending 防重）；
  - `Space` 批量模式下沿用卡片勾选；
  - `Esc` 退出批量选择；`?`（或 Shift+/）打开快捷键帮助弹层。
- 输入框/textarea/select/contenteditable、组合键、输入法组合态、其它 Arco 弹层打开时不拦截；监听只挂在 HomeView / MasonryGrid 内部，卸载即失效。
- `InspirationCard` 增加可选 `tabIndex` prop，主链接绑定 `tabindex`；已有 Enter/Space/焦点样式保持。

## 3. 深色模式

- `web/src/utils/theme.ts`：主题模式读取/写入（`localStorage` 键 `theme-mode`）、系统偏好判断、模式解析、DOM 应用（`html[data-theme]`、`body[arco-theme]`、`color-scheme`）。
- `useUiStore`：`themeMode` / `resolvedTheme` / `initTheme()` / `setThemeMode()`，监听 `prefers-color-scheme` 变化；`main.ts` 在挂载前调用 `initTheme()`。
- `web/index.html` 首屏内联脚本在模块执行前先把解析后的主题写到 `html[data-theme]`，减少刷新闪白。
- `AppLayout.vue` running head 增加主题菜单（浅色/深色/跟随系统 + 当前项勾选 + aria-label）。
- `styles/arco-theme.css`：
  - 浅色块补齐 `--pine-fill` / `--pine-fill-hover` / `--seal-fill` / `--seal-fill-hover` / `--on-accent` / 行 hover / 遮罩 / 半透明标签底 / 信息·成功·警告·危险软底与边框等语义令牌；
  - 新增 `html[data-theme='dark']` / `html[data-theme='dark'] body` / `body[arco-theme='dark']` 深色块，覆盖纸面、墨线、松烟绿、朱砂与 Arco primary/danger/success/warning/text/bg/border/fill 变量；
  - 主按钮、开关、表格 hover、tooltip、弹层遮罩、输入焦点等改用语义令牌；实心主色/朱砂使用 `--pine-fill` / `--seal-fill` + `--on-accent`，避免深色下复用纸面文字色导致对比度不足。
- 扫白底：CSS 中的旧浅色常量（`#fff` 背景、`#e5e7eb` 边框、`#faf9f4`/`#f4f2ea` 纸面、软状态底、蓝紫提示底等）已按语义归并到令牌；保留图片/视频遮罩上的白字和深色预览底；模板/脚本中的内联色同步改为 `var(--...)`。
- 图表：`ArcoChart` 监听 `data-theme` 变化，深色下替换消费方显式写死的浅色 token 并使用深色色板；暗色 tooltip/坐标轴/图例随主题重绘。

## 4. 响应式

- 新增 `web/src/constants/breakpoints.ts`：`shell=1024`、`content=900`、`mobile=767`、`narrow=600`；`AppLayout` 的 `matchMedia` 查询复用 `SHELL_COMPACT_MEDIA_QUERY`。
- 全库 47 个文件的 82 处 `@media` 宽度值归并到上述四档：`1200→1024`、`720/700/768→767`、`640/480→600`；`min-width: 768px and max-width: 1024px` 作为 767/1024 边界保留。
- 外壳行为保持现状：宽屏侧栏 216px，≤1024px 收为 64px 图标栏；≤600px 页眉/边距进一步收紧。
- 组件级窄屏规则仍由各组件自己负责（表格横向滚动、弹层 max-width、触控命中区等），`responsive.css` 保留全局兜底与 `pointer: coarse` 规则。

## 5. 验证

- 前端：`vue-tsc --noEmit` 通过；`vitest run` 全量 **283 个测试文件 / 2,849 条**通过；
  新增/扩展主题工具、UI store、HomeView 键盘、响应式常量单测。
- 格式：`npm run format:check` 通过（90 个改动文件）。
- 门禁：按改动文件裁剪执行（见提交信息）；`npm run build` 在本地因 esbuild 临时文件
  `Access is denied` 环境问题失败（代码转换已完成 2,456 modules，非类型/语法错误）。
- 手工验收矩阵：375 / 600 / 768 / 834 / 1024 / 1440 宽度；首页、详情、搜索、合集、
  人物、采集、任务、AI 模型、上传页及弹层；浅/深/跟随系统切换与刷新持久化。

## 6. 已知边界

- i18n 未纳入本轮，UI 文案仍为中文；后续若做需单独处理 vue-i18n、Arco locale 与后端错误文案。
- 首页 Enter 仍是打开详情/新标签（未新增首页灯箱）；如需灯箱另行设计图片列表与焦点回归。
- 深色模式目前通过令牌与静态扫描 + 单测保证，未引入视觉快照回归；后续改组件样式时继续优先引用语义令牌。
- 网格密度列数断点（`constants/gridDensity.ts` 的 700/1000/1400）是内容密度策略，不是页面媒体查询断点。
