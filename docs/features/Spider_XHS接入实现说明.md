# Spider_XHS 接入实现说明（方案 A）

> **状态**：方案 A 已接入（2026-12-19，实验性）。外部 Spider_XHS 通过独立虚拟环境 + 桥接脚本 + 子进程调用；前端入口位于「采集管理 → 采集任务 → 小红书 · Spider_XHS」通道（`SpiderXhsCard`），也可直接使用 API。
> 真源：`backend/app/services/spider_xhs/bridge.py`、`backend/app/services/spider_xhs/importer.py`、`backend/app/services/task_runners/spider_xhs_fetch.py`、`backend/app/routers/spider_xhs.py`、`backend/scripts/spider_xhs_bridge.py`。

## 1. 为什么选方案 A

`cv-cat/Spider_XHS` 是 Python 采集库/示例工程，不是 F2 那样的命令行工具，且依赖独立
（Python 3.10+、Node.js 20+、`PyExecJS`、`curl_cffi`、`openpyxl` 等）并需要完整小红书 Cookie。
如果直接 import 进后端，容易与后端 Python 3.12 环境冲突，也会把第三方签名 JS 运行依赖耦合进主服务。

方案 A 采用「**外部仓库 + 独立虚拟环境 + 仓库内桥接脚本 + 子进程**」：

```text
后端 API / 任务队列
  └─ spider_xhs_fetch 任务
       └─ 外部 Spider_XHS 虚拟环境 Python
            └─ backend/scripts/spider_xhs_bridge.py（只依赖标准库 + 外部环境的 requests）
                 ├─ 调用 XHS_Apis / XHSPcAuth
                 ├─ 下载媒体到 storage/spider_xhs/task_{id}/
                 └─ 写 manifest.json
       └─ importer：校验 / 去重 / 复制入库 / 缩略图 / 博主关联 / 向量回填
```

后端不直接修改 Spider_XHS 源码，也不把 Cookie 放进命令行参数；Cookie 复用项目
`storage/cookies/xiaohongshu_cookies.json`（通过文件路径传给子进程）。

## 2. 外部环境准备

1. 将 Spider_XHS 克隆到仓库外的独立目录（默认 `C:/Users/Administrator/Desktop/Spider_XHS`）：

   ```bash
   git clone https://github.com/cv-cat/Spider_XHS.git C:/Users/Administrator/Desktop/Spider_XHS
   ```

2. 在外部目录创建独立 Python 环境并安装依赖（Python 3.10+，同时需要 Node.js 20+ 用于签名脚本）：

   ```bash
   cd C:/Users/Administrator/Desktop/Spider_XHS

   # 方式一：venv（<dir>/.venv 可被自动探测）
   python -m venv .venv
   .venv/Scripts/python.exe -m pip install -r requirements.txt

   # 方式二：使用 miniconda3 独立环境（需在 .env 显式指定 SPIDER_XHS_PYTHON）
   conda create -y -n spider_xhs python=3.10
   "D:/Program Files/miniconda3/envs/spider_xhs/python.exe" -m pip install -r requirements.txt
   ```

   Node 侧还要执行 `npm install` 安装 `package.json` 声明的 `crypto-js`（克隆/快照默认不含
   `node_modules`，部分 JS 辅助脚本会 `require('crypto-js')`）：

   ```bash
   npm install
   ```

3. 在项目 `backend/.env` 配置：

   ```bash
   SPIDER_XHS_DIR=C:/Users/Administrator/Desktop/Spider_XHS
   # 留空自动探测 <dir>/.venv 或 <dir>/venv；用 conda 环境时填其 python.exe 路径
   SPIDER_XHS_PYTHON=
   SPIDER_XHS_TIMEOUT_SECONDS=600
   # 每篇笔记之间的随机延时区间（秒），降低连续请求触发风控的风险
   SPIDER_XHS_NOTE_DELAY_MIN=1.5
   SPIDER_XHS_NOTE_DELAY_MAX=3.5
   ```

4. 准备小红书 Cookie：在采集管理页导入或点击「一键获取小红书 Cookie」，文件落在
   `storage/cookies/xiaohongshu_cookies.json`（需含 `web_session` / `a1`）。

## 3. 接口与任务

- `GET /api/spider-xhs/status`：检查外部目录、独立 Python、桥接脚本、小红书 Cookie 是否就绪，
  返回 `available`、`cookie_ok`、`node_ok` 与中文 `reasons` / `warnings`（缺少 Node.js 只作警告）。
- `POST /api/spider-xhs/fetch`：创建 `spider_xhs_fetch` 异步任务，请求体：
  `mode`（`note` / `search` / `user` / `likes` / `collects` / `comments`）、
  `query` 或 `url`、`limit`（1~200）、`sort_type`（0~4）、`note_type`（0~2）。
  同一时间只允许一条小红书采集/关注同步任务，已有进行中任务时返回 `409`。
- 任务结果通过 `GET /api/tasks/{task_id}` 查询，包含 `notes_found` / `total_media` /
  `imported` / `skipped_duplicate` / `skipped_seen` / `failed` / `errors` / `bridge_errors` /
  `comments_count` / `comments`（前 50 条预览）/ `comments_truncated` / `manifest_path` / `log_path`；
  任务中心任务类型显示「小红书 Spider_XHS 采集」。

示例：

```bash
curl -X POST http://127.0.0.1:18888/api/spider-xhs/fetch \
  -H "Content-Type: application/json" \
  -d '{"mode":"search","query":"JK制服","limit":20}'
```

## 4. 采集模式与 manifest

桥接脚本输入模式：

| 模式 | 需要参数 | 行为 |
| --- | --- | --- |
| `note` | `url`（笔记链接） | 拉单篇详情并下载图集全部图片或视频 |
| `search` | `query`、`limit`、`sort_type`、`note_type` | 搜索笔记 → 逐篇拉详情/下载 |
| `user` | `url`（主页链接或 user_id）、`limit` | 博主主页笔记（分页级接口按 limit 主动停止翻页） |
| `likes` | `url`（自己的主页链接）、`limit` | 喜欢列表笔记（按 limit 主动停止翻页） |
| `collects` | `url`（自己的主页链接）、`limit` | 收藏列表笔记（按 limit 主动停止翻页） |
| `comments` | `url`（笔记链接） | 仅拉取评论，不下载媒体；完整列表在 manifest，任务结果带前 50 条预览 |

manifest 结构（`storage/spider_xhs/task_{id}/manifest.json`）：

```json
{
  "version": 1,
  "mode": "search",
  "notes": [
    {
      "note_id": "...",
      "note_url": "https://www.xiaohongshu.com/explore/...",
      "note_type": "图集",
      "title": "...",
      "desc": "...",
      "user_id": "...",
      "nickname": "...",
      "home_url": "...",
      "tags": ["穿搭"],
      "media_files": [
        {"path": "{note_id}/image_00.jpg", "type": "image", "url": "https://..."}
      ],
      "interact_info": {"liked_count": "..."}
    }
  ],
  "comments": [],
  "errors": []
}
```

单篇失败写入 `errors` 不阻断整批；命中登录失效、验证码、限流、账号异常等致命风控时立即终止整轮，
连同初始化/Cookie 认证级失败写入 `error` 并返回非零退出码。每篇笔记之间会按
`SPIDER_XHS_NOTE_DELAY_MIN` ~ `SPIDER_XHS_NOTE_DELAY_MAX` 随机等待。

## 5. 入库口径

`importer.import_spider_xhs_manifest`：

- 媒体合法性复用 `file_service.validate_media`，大小受 `MAX_IMAGE_UPLOAD_MB` / `MAX_VIDEO_UPLOAD_MB` 约束；
- 去重：内容 SHA-256（`find_duplicate_by_hash`）+ `scraper_seen_urls`（导入前同时检查笔记 URL 与
  媒体 URL：每个媒体入库后登记媒体 URL，整篇笔记无失败媒体时登记笔记 URL，有失败则保留重试机会；素材进垃圾桶时
  按 `source_url`（笔记 URL）写墓碑）；
- 入库字段：`source_type=scraper`、`source_url=笔记页 URL`、`source_author=昵称`、
  `caption=正文/标题`、`quality_status=pending`、`media_type=image/video`；
- 图片/视频缩略图复用 `file_service.generate_thumbnail`（视频 ffmpeg 首帧）；
- 本地 `bloggers` 表已有同 `platform_user_id`/主页的小红书博主时自动建立博主关联；
- 登记向量回填任务；不自动触发 AI 打标；源媒体保留在任务输出目录以便失败重试/追溯；
- 单条媒体失败只回滚当前条并清理已复制文件，不影响同批其它素材。

## 6. 限制与风险

- **授权风险**：Spider_XHS 仓库无明确 LICENSE 文件，README 正文声明「仅供学习交流使用，禁止任何商业化行为」；如需商用/对外服务请先与作者确认授权，或只参考接口设计不直接复用代码。
- **Cookie/风控**：需要有效完整 Cookie，过期或触发风控时桥接返回错误；建议自备代理（可设置 `SPIDER_XHS_PROXIES` 环境变量为 JSON）。
- **搜索覆盖**：搜索走平台推荐排序流，不是全站穷举；`limit` 有上限。
- **并发互斥**：`spider_xhs_fetch` 与 CDP 小红书采集、关注同步任务同一时间只允许一条，避免并发加重风控；
  已有进行中任务时创建接口返回 409。
- **分页上限**：`user/likes/collects` 改走 Spider_XHS 分页级接口并按 `limit` 主动停止翻页（旧版外部库缺少
  分页接口时才回退全量接口并打印警告）。
- **评论结果**：`comments` 模式的完整评论只保存在任务目录 `manifest.json`，任务结果提供前 50 条预览与
  `comments_truncated` 标记；暂不入素材库/独立评论表。
- **无独立增量状态库**：每次任务按 manifest + 内容哈希/seen URL 去重，不维护 Spider_XHS 侧增量游标。
- **输出目录**：`storage/spider_xhs/task_{id}/` 默认保留（便于审计/重试）；每次运行前会清空该任务旧输出，
  长期运行仍需按磁盘情况清理。

## 7. 测试验证

- `backend/tests/test_unit_spider_xhs.py`：桥接脚本 Cookie 解析/笔记归一化/note+search 流程、空结果写
  manifest、致命风控终止、评论非列表报错、分页级 `limit` 截断；外部环境探测/命令构造/输出目录清理；
  manifest 入库/去重/越界拒绝/博主关联/失败不登记笔记 URL；任务执行器（含评论预览）与 409 互斥。
- 相关既有模块：`[采集与f2通道](采集与f2通道.md)`、`[异步任务体系](异步任务体系.md)`、`[配置项参考](../overview/配置项参考.md)`。
