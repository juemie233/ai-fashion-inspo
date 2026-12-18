# media-worker

Python 后端的媒体处理 sidecar 试点（Rust）。

当前提供两个二进制：

- `media-worker`：`hash`、`thumbnail`、`archive`、`batch`、`hash-tree`、`verify-copy`
- `storage-audit`：只读扫描 images/thumbnails/videos，报告缺失、孤立、大小/哈希不一致

## 非 C 盘工具链

本机 Rust 工具链和构建缓存必须放在 D 盘：

```bash
export RUSTUP_HOME='D:\tools\rustup'
export CARGO_HOME='D:\tools\cargo'
export CARGO_TARGET_DIR='D:\tools\cargo-target\fashion-inspo'
export PATH="/d/tools/cargo/bin:$PATH"
```

## 构建与测试

```bash
cd backend/rust/media-worker
cargo test
cargo build --release
```

## 命令

```bash
media-worker hash <input>
media-worker thumbnail <input> <output> --max-width 400 --max-height 600 --quality 85
```

流式 ZIP（从 stdin 读 manifest，不把整个 ZIP 放内存）：

```bash
echo '{"entries":[{"path":"G:/.../a.webp","archive":"0001_a.webp"}]}' | media-worker archive D:/exports/out.zip
```

常驻批量模式（Python 调用方保持进程存活，按行 stdin/stdout 收发 JSON）：

```text
{"id":"1","op":"hash","input":"G:/.../a.webp"}
{"id":"2","op":"thumbnail","input":"G:/.../b.webp","output":"D:/.../b.jpg","max_width":400,"max_height":600,"quality":85}
```

输出：

```json
{"id":"1","ok":true,"sha256":"...","bytes":123}
{"id":"2","ok":true,"output":"D:/.../b.jpg","width":337,"height":600,"source_width":2160,"source_height":3840}
```

## hash-tree / verify-copy（备份与恢复全量校验）

并行计算目录树 SHA-256（`rayon` + `walkdir`，与备份 manifest 的 `hashes` 同构）：

```bash
media-worker hash-tree G:/fashion-inspo-storage \
  --dirs images,thumbnails,videos --output D:/tmp/hashes.json
```

输出字段：`root`、`dirs`、`files`、`bytes`、`hashes`（`{"相对路径":"小写sha256"}`）、
`errors`、`elapsed_ms`。`--dirs` 省略时扫描整个根目录；目录不存在跳过；单文件失败进
`errors` 而非静默忽略。

双目录全量比对（相对路径、大小、SHA-256）：

```bash
media-worker verify-copy G:/fashion-inspo-storage E:/backups/2026-12-17/storage \
  --exclude-dirs "logs,tmp,lancedb,lancedb_backup_*" \
  --live-source --output D:/tmp/verify.json
```

输出字段：`ok`、`total`、`dest_files`、`checked`、`bytes_hashed`、`missing`、
`source_only`、`changed`、`corrupt`、`extra`、`size_mismatches`、`errors`、
`live_source`、`elapsed_ms` 等。语义：

- `corrupt`：大小相同、SHA-256 不同且不是「源端更新」（静默损坏，判失败）；
- `missing`：源端有、目标端缺失（判失败）；带 `--live-source` 时归入
  `source_only`，视为备份快照后源端新增，不判失败（备份完整性由冻结的目录统计兜底）；
- `source_only`：`--live-source` 下仅存在于源端的文件（目标端没有，仅报告）；
- `size_mismatches`：大小不同；带 `--live-source` 时同时记入 `changed`，视为
  「备份后源端又写」不算失败；不带 `--live-source`（恢复校验）时判失败；
- `changed`：`--live-source` 下大小变化，或大小相同但源端 mtime 晚于目标端
  （说明备份后源端被改写），不计失败；
- `extra`：目标端多出的文件，或扫描后源端已删除的文件（仅报告）；
- `--exclude-dirs` 按路径组件匹配，支持 `前缀*` 通配；`--dirs` 可限定一级目录。

退出码：成功生成报告返回 0（是否通过看 JSON 的 `ok`）；参数/根目录错误返回 1。
读取失败记录在 `errors`。默认并行度用满逻辑核；机械硬盘上并行随机读可能因寻道退化，
可用 `RAYON_NUM_THREADS=1`（或 2）限制。

## storage-audit

从数据库导出 expected JSON：

```json
{"expected":[{"path":"images/2026-09/a.webp","size":123,"sha256":"..."}]}
```

```bash
storage-audit G:/fashion-inspo-storage manifest.json \
  --dirs images,thumbnails,videos --output report.json --hash
```

边界：不连数据库、不删除/移动文件；只读扫描。

## 门禁与 CI

- 改动 `backend/rust/**` 时，本地门禁第 14 项会执行 `cargo fmt --check`、
  `cargo clippy --all-targets --locked -- -D warnings`、`cargo test --locked`；
  本机找不到 `cargo` 时该步骤打印跳过，CI 的独立 `rust` job 仍会覆盖。
- 本机未设置工具链环境变量时脚本会尝试回退到 D 盘目录（`RUSTUP_HOME`/`CARGO_HOME`/
  `CARGO_TARGET_DIR`）；跨平台开发环境自行配置工具链即可。

## 边界

- 不连数据库、不读业务配置
- 不处理视频、不计算 pHash
- 生产 API 只做**可选**接入：archive（合集导出 ZIP，按素材数阈值启用）、
  storage-audit（完整性巡检 / 备份前预检、深度校验）与 hash-tree/verify-copy
  （`backup_data.sh --verify-hash` / `restore_data.sh --verify-hash`，失败/二进制缺失
  自动回退 Python）；均默认关闭或按需启用，详见
  `docs/features/后端Rust重构评估与媒体处理试点.md` 与 `docs/ops/数据备份与恢复.md`
