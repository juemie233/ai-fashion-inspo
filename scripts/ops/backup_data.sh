#!/bin/bash
# AI 穿搭素材库 — 数据备份脚本（增强版）
#
# 用法:
#   bash scripts/ops/backup_data.sh <目标目录> [--allow-same-disk] [--verify-hash] [--verify-sample N] [--keep N]
#
# 示例:
#   bash scripts/ops/backup_data.sh E:/fashion-inspo-backups           # 推荐：异盘
#   bash scripts/ops/backup_data.sh D:/backups --verify-hash           # 全量 SHA-256 校验
#   bash scripts/ops/backup_data.sh E:/fashion-inspo-backups --keep 5  # 保留最近 5 份成功备份
#   bash scripts/ops/backup_data.sh backups --allow-same-disk          # 临时同盘备份
#
# 能力（对应 docs/wayfinder/backup-disaster-recovery/T3/T4/T6/T7）:
#   - SQLite 一致性快照（Python sqlite3.backup，后端运行中可安全备份）
#   - 额外导出 SQL 明文（iterdump），DB 损坏时的抢救双保险
#   - robocopy 全量 storage/，排除可重建的 _crop_backup / logs / tmp 等
#   - face-service 人脸注册库（face-service/face_service.db）一致性快照：
#     与主库隔离、不在 storage/ 下，storage 镜像覆盖不到；未部署 face-service
#     时缺失只写告警、不判备份失败
#   - 热写入收敛：后台任务持续写入（标签分析/lancedb）时自动增量修复，
#     并以「冻结源端清单」为校验基准（时点快照语义，不与实时源端比对）
#   - 运行时配置（.env / prompt 配置 / web/.env.local）+ git HEAD
#   - 备份后校验：integrity_check、SQL 内存试导、必备目录、文件数/字节数比对
#   - manifest.json 清单 + SUCCESS/FAILED 标记 + 可靠退出码
#   - 并发锁 backup.lock（防止计划任务与启动补备撞车）；过期锁（被强杀的残留）
#     自动清除，见下方 LOCK_MAX_AGE_HOURS
#   - 素材存储根跟随 app.config 的 storage_root（.env 的 STORAGE_ROOT），
#     数据盘迁移后不会备份到旧树
#   - rotation：成功备份保留最近 N 份（默认 3，可用 --keep / BACKUP_KEEP_COUNT 配置），
#     超过后删除最旧的；失败备份独立保留最近 3 份
#   - 容量预检：目标盘剩余空间不足（DB+5GB）直接失败，低于 30GB 告警
#
# 退出码:
#   0 全部成功（含「已有备份在跑，跳过」）
#   1 参数错误 / 同盘拒绝
#   2 备份或校验失败
#
# 注意：本脚本只做备份，不注册计划任务、不停启服务（项目约定）。

set -u

# Windows 下 Python 管道默认 GBK，强制 UTF-8 输出避免中文日志/print 乱码
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

cd "$(dirname "$0")/../.."
PROJECT_ROOT="$(pwd -W 2>/dev/null || pwd)"

# ── 解析「生效的」素材存储根：优先 app.config（读 .env 的 STORAGE_ROOT）──
# 为什么不能写死 backend/storage：数据盘迁移后（.env 里 STORAGE_ROOT=G:/...），写死会去
# 备份旧目录下那份**已不再变化**的树，还会写上 SUCCESS——静默备错数据。
# 回退到旧树时把来源记进 manifest（storage_dir_source=fallback）：调度器看不到 stdout，
# 只有落进 manifest 与告警列表，才能被事后校验/审计发现「这次备的可能不是现网那棵树」。
STORAGE_DIR=""
STORAGE_DIR_SOURCE="config"
if command -v python >/dev/null 2>&1; then
  STORAGE_DIR="$(cd backend 2>/dev/null && python -c 'from app.config import settings; print(settings.storage_root)' 2>/dev/null)"
fi
case "$STORAGE_DIR" in
  /*|[A-Za-z]:*) : ;;   # 绝对路径（POSIX 或 Windows 盘符）
  *) STORAGE_DIR="" ;;
esac
if [ -z "$STORAGE_DIR" ] || [ ! -d "$STORAGE_DIR" ]; then
  STORAGE_DIR="$PROJECT_ROOT/backend/storage"
  STORAGE_DIR_SOURCE="fallback"
  echo "⚠ 未能从 app.config 读到 storage_root（或目录不存在），回退 $STORAGE_DIR"
  echo "⚠ 若数据盘已迁移，本次备份的可能不是现网素材树；已在 manifest 标记 fallback 并计入告警。"
fi

# DB 路径同样跟随 DATABASE_URL：写死 backend/fashion_inspo.db 在自定义数据库路径下会备错库
DB_PATH=""
if command -v python >/dev/null 2>&1; then
  DB_PATH="$(cd backend 2>/dev/null && python -c 'from app.config import settings; print(settings.db_file_path)' 2>/dev/null)"
fi
case "$DB_PATH" in
  /*|[A-Za-z]:*) : ;;
  *) DB_PATH="$PROJECT_ROOT/backend/fashion_inspo.db" ;;
esac

# 人脸子服务库：face-service/app/storage.py 固定为 face-service/face_service.db，
# 与主库隔离且不在 storage/ 下（storage 镜像覆盖不到），必须单独快照（见步骤 1.1）
FACE_DB_PATH="$PROJECT_ROOT/face-service/face_service.db"

# ── 参数解析 ──
TARGET=""
ALLOW_SAME_DISK=0
VERIFY_HASH=0
KEEP_COUNT=""
# 抽样哈希数量：默认 200。只校验「大小相同但内容不同」的静默损坏，
# 成本约 N×单文件（200 张图≈数十 MB），比全量 --verify-hash 便宜几个数量级。
VERIFY_SAMPLE=200
while [ $# -gt 0 ]; do
  case "$1" in
    --allow-same-disk) ALLOW_SAME_DISK=1; shift ;;
    --verify-hash) VERIFY_HASH=1; shift ;;
    --verify-sample)
      [ $# -ge 2 ] || { echo "--verify-sample 需要参数"; exit 1; }
      VERIFY_SAMPLE="$2"; shift 2 ;;
    --keep)
      [ $# -ge 2 ] || { echo "--keep 需要参数"; exit 1; }
      KEEP_COUNT="$2"; shift 2 ;;
    -h|--help)
      sed -n '2,38p' "$0"; exit 0 ;;
    -*)
      echo "未知参数: $1"; exit 1 ;;
    *)
      if [ -z "$TARGET" ]; then TARGET="$1"; else echo "多余的位置参数: $1"; exit 1; fi
      shift ;;
  esac
done

case "$VERIFY_SAMPLE" in
  ''|*[!0-9]*) echo "错误：--verify-sample 必须是非负整数（当前：$VERIFY_SAMPLE）"; exit 1 ;;
esac

# 保留份数优先级：--keep > BACKUP_KEEP_COUNT 环境变量 > backend/.env 的
# backup_keep_count > 3。脚本由 schtasks 和启动补备两条通道调用，读 settings
# 才能让两边的 .env 配置一致生效。
if [ -z "$KEEP_COUNT" ]; then
  KEEP_COUNT="${BACKUP_KEEP_COUNT:-}"
fi
if [ -z "$KEEP_COUNT" ] && command -v python >/dev/null 2>&1; then
  KEEP_COUNT="$(cd backend 2>/dev/null && python -c 'from app.config import settings; print(settings.backup_keep_count)' 2>/dev/null)"
fi
# Python 不可用时的最终兜底；正常情况下 Settings 默认值就是 3
[ -z "$KEEP_COUNT" ] && KEEP_COUNT=3
case "$KEEP_COUNT" in
  ''|*[!0-9]*) echo "错误：备份保留份数必须是非负整数（当前：${KEEP_COUNT:-空}）"; exit 1 ;;
esac
if [ "$KEEP_COUNT" -lt 1 ]; then
  echo "错误：备份保留份数必须 >= 1（当前：$KEEP_COUNT）"
  exit 1
fi
echo "保留策略：成功备份保留最近 $KEEP_COUNT 份，超出后删除最旧"

if [ -z "$TARGET" ]; then
  echo "错误：必须指定备份目标目录。"
  echo "示例: bash scripts/ops/backup_data.sh E:/fashion-inspo-backups"
  exit 1
fi

# 先创建目标根目录（存在或新建），再解析为规范的 Windows 绝对路径
mkdir -p "$TARGET" || { echo "无法创建目标目录: $TARGET"; exit 1; }
TARGET_ROOT="$(cd "$TARGET" && pwd -W 2>/dev/null || pwd)"

# ── 容量预检（2026-11-06 数据库审查 P2-11）──
# 单份备份约 25GB；E 盘余量不足时先失败，避免跑到一半 robocopy 失败并留下半套备份。
AVAIL_KB="$(df -Pk "$TARGET_ROOT" 2>/dev/null | awk 'NR==2 {print $4}')"
DB_BYTES="$(stat -c %s "$DB_PATH" 2>/dev/null || echo 0)"
case "$DB_BYTES" in ''|*[!0-9]*) DB_BYTES=0 ;; esac
case "$AVAIL_KB" in ''|*[!0-9]*) AVAIL_KB="" ;; esac
if [ -n "$AVAIL_KB" ]; then
  # 至少留出「DB 快照 + 5GB」；storage 体积大，经验上 25GB 以下直接告警
  REQUIRED_KB=$(( DB_BYTES / 1024 + 5 * 1024 * 1024 ))
  if [ "$AVAIL_KB" -lt "$REQUIRED_KB" ]; then
    echo "错误：备份目标可用空间不足（剩余 $((AVAIL_KB / 1024)) MB，至少需要 $((REQUIRED_KB / 1024)) MB）。"
    echo "请清理旧备份或更换目标磁盘后重试。"
    exit 1
  fi
  if [ "$AVAIL_KB" -lt $((30 * 1024 * 1024)) ]; then
    echo "⚠ 备份目标剩余 $((AVAIL_KB / 1024 / 1024)) GB，低于建议的 30GB；请关注保留策略。"
  fi
fi

# ── 同盘检测：目标与项目在同一物理盘符时拒绝（除非 --allow-same-disk）──
_drive_letter() {
  local w
  w="$(cygpath -w "$1" 2>/dev/null || echo "$1")"
  if [[ "$w" =~ ^([A-Za-z])[:\\\\/] ]]; then
    echo "${BASH_REMATCH[1]^^}"
  fi
}
PROJ_DRIVE="$(_drive_letter "$PROJECT_ROOT")"
TGT_DRIVE="$(_drive_letter "$TARGET_ROOT")"
if [ "$ALLOW_SAME_DISK" -ne 1 ] && [ -n "$PROJ_DRIVE" ] && [ -n "$TGT_DRIVE" ] && [ "$PROJ_DRIVE" = "$TGT_DRIVE" ]; then
  echo "错误：备份目标与项目位于同一盘符（$PROJ_DRIVE:），无法防磁盘损坏。"
  echo "请指定其他磁盘（如 E:/fashion-inspo-backups），或加 --allow-same-disk 强制同盘备份。"
  exit 1
fi

# ── 并发锁（锁放目标根，所有触发通道互斥）──
#
# ⚠ 过期锁自愈（实测踩坑）：下面的 trap 只在脚本正常/可捕获退出时执行；被强杀
# （后端被 stop、关机）时锁会永久留在目标根，之后**每一次**备份都被「已有备份在
# 进行中」挡掉——实测 2026-09-19 那次中断后，接下来 7 天没有一次备份跑成功。
#
# 判据：锁目录 mtime 超过 LOCK_MAX_AGE_HOURS 即视为上次被中断的残留（正常一次备份
# 只要几分钟，6 小时上限非常宽松）。锁里记的 pid 只用于报错提示——MSYS 的 pid 与
# Windows pid 不是同一套，不靠它做生死判断。可用 BACKUP_LOCK_MAX_AGE_HOURS 覆盖。
LOCK_MAX_AGE_HOURS="${BACKUP_LOCK_MAX_AGE_HOURS:-6}"
LOCK_DIR="$TARGET_ROOT/.backup.lock"
if [ -d "$LOCK_DIR" ]; then
  _lock_mtime="$(stat -c %Y "$LOCK_DIR" 2>/dev/null || echo "")"
  _lock_pid="$(cut -d" " -f1 "$LOCK_DIR/pid" 2>/dev/null || echo "")"
  # 锁龄判据必须 fail-closed：mtime 读不到（stat 失败/权限/非 GNU stat）时按「进行中」
  # 处理并跳过本次，绝不因为「读不到时间」就删掉别人正在使用的锁——那会让并发保护
  # 失效，同一目标根下两个备份并行写快照、并发跑 rotation。
  case "$_lock_mtime" in
    ''|*[!0-9]*)
      echo "已有备份在进行中（锁存在但 mtime 不可读，pid=${_lock_pid:-未知}），本次跳过。"
      exit 0
      ;;
  esac
  _lock_age_s=$(( $(date +%s) - _lock_mtime ))
  if [ "$_lock_age_s" -gt $((LOCK_MAX_AGE_HOURS * 3600)) ]; then
    echo "发现过期锁（已 $((_lock_age_s / 3600)) 小时，pid=${_lock_pid:-未知}）：判为上次被中断的残留，清除后继续。"
    rm -rf "$LOCK_DIR" 2>/dev/null || true
  else
    echo "已有备份在进行中（锁存在 $((_lock_age_s / 60)) 分钟，pid=${_lock_pid:-未知}），本次跳过。"
    exit 0
  fi
fi
if ! mkdir "$LOCK_DIR" 2>/dev/null; then
  echo "已有备份在进行中（锁存在：$LOCK_DIR），本次跳过。"
  exit 0
fi
echo "$$ $(date '+%Y-%m-%d %H:%M:%S')" > "$LOCK_DIR/pid" 2>/dev/null || true
trap 'rm -rf "$LOCK_DIR" 2>/dev/null || true' EXIT

STAMP="$(date +%Y-%m-%d_%H%M%S)"
DEST="$TARGET_ROOT/$STAMP"
mkdir -p "$DEST" || { echo "无法创建本次备份目录: $DEST"; exit 1; }

# 日志：同时写本次备份目录与「实际素材存储根」下的 logs/backup.log
# （与后端 backup_service 读的 settings.storage_root/logs/backup.log 是同一个文件）
LOG_DIR="$STORAGE_DIR/logs"
mkdir -p "$LOG_DIR"
LOGFILE="$LOG_DIR/backup.log"
exec > >(tee -a "$DEST/backup.log" "$LOGFILE") 2>&1

echo "=============================================="
echo "  数据备份  $STAMP"
echo "=============================================="
echo "目标目录: $DEST"
echo "项目根:   $PROJECT_ROOT"
echo "哈希校验: $([ "$VERIFY_HASH" -eq 1 ] && echo 全量SHA-256 || echo "抽样 ${VERIFY_SAMPLE} 个")"
echo ""

# ── 0. 备份前完整性预检（只读；不阻塞备份）──
# 优先走 Rust storage-audit；未配置/失败自动回退 Python。预检发现问题只写告警，
# 不因为源端本来就有缺失/孤立文件而拒绝备份。
# 设置 BACKUP_PREFLIGHT_VERIFY_HASH=1 时额外比对 DB 中的 file_size/content_hash
# （Rust 并行 SHA-256；会完整读一遍素材，耗时随体积增长，默认关闭）。
PREFLIGHT_JSON="$DEST/.integrity_preflight.json"
PREFLIGHT_ARGS=(--json "$PREFLIGHT_JSON")
if [ "${BACKUP_PREFLIGHT_VERIFY_HASH:-0}" = "1" ]; then
  PREFLIGHT_ARGS+=(--verify-hash)
fi
echo ">>> [0/5] 备份前存储完整性预检（只读）..."
if python backend/scripts/storage_audit_preflight.py "${PREFLIGHT_ARGS[@]}"; then
  echo "  预检报告: $PREFLIGHT_JSON"
else
  echo "  ⚠ 预检未生成（不影响本次备份），manifest 会记录 warning"
fi
echo ""

BACKUP_FAILED=0
fail() {
  echo "  !!! $1"
  BACKUP_FAILED=1
}

# ── 1. 数据库一致性快照 + SQL 明文导出 ──
echo ">>> [1/5] 备份数据库（一致性快照 + SQL 导出）..."
DB_OK=0
if [ -f "$DB_PATH" ]; then
  python - "$DB_PATH" "$DEST/fashion_inspo.db" "$DEST/fashion_inspo.sql" <<'PYEOF'
import sqlite3, sys
src_path, db_dest, sql_dest = sys.argv[1], sys.argv[2], sys.argv[3]
src = sqlite3.connect(src_path)
dst = sqlite3.connect(db_dest)
with dst:
    src.backup(dst)  # backup API 自动处理 WAL，在线安全
src.close()
dst.close()
# SQL 明文导出（不依赖 sqlite3 CLI）
con = sqlite3.connect(db_dest)
with open(sql_dest, "w", encoding="utf-8") as f:
    for line in con.iterdump():
        f.write(f"{line}\n")
con.close()
print("  数据库快照 + SQL 导出完成")
PYEOF
  DB_OK=$?
else
  fail "未找到数据库文件（$DB_PATH），跳过数据库备份"
fi
[ "$DB_OK" -ne 0 ] && fail "数据库快照/导出失败（python 退出码 $DB_OK）"
echo ""

# ── 1.1 人脸识别子服务库（face-service/face_service.db）一致性快照 ──
# 该库与主库隔离、也不在 storage/ 下（storage 镜像覆盖不到），必须单独备份。
# 未部署 face-service 时文件不存在属正常：只打印提示并在 manifest 告警，不判失败。
FACE_DB_OK=0
if [ -f "$FACE_DB_PATH" ]; then
  mkdir -p "$DEST/face-service"
  python - "$FACE_DB_PATH" "$DEST/face-service/face_service.db" <<'PYEOF'
import sqlite3, sys
src_path, dest_path = sys.argv[1], sys.argv[2]
src = sqlite3.connect(src_path)
dst = sqlite3.connect(dest_path)
with dst:
    src.backup(dst)  # backup API：face-service 运行中也能取到一致性快照
src.close()
dst.close()
print("  人脸库快照完成")
PYEOF
  FACE_DB_OK=$?
  [ "$FACE_DB_OK" -ne 0 ] && fail "人脸库快照失败（python 退出码 $FACE_DB_OK）"
else
  echo "  未发现人脸库（$FACE_DB_PATH），跳过（未部署 face-service 时属正常）"
fi
echo ""

# ── 2. 素材存储（robocopy 镜像，排除可重建/临时目录）──
echo ">>> [2/5] 备份素材存储（robocopy）..."
STORAGE_OK=0
if [ -d "$STORAGE_DIR" ]; then
  if command -v robocopy >/dev/null 2>&1; then
    # 退出码 0-7 成功；/XD 目录名在源下任意层级匹配，支持通配。
    # _pre_reset_snapshot / _pre_restore_snapshot 为 reset/restore 前的 7 天临时
    # 安全网（内含整库素材副本），不应重复打进长期备份，故一并排除。
    robocopy "$STORAGE_DIR" "$DEST/storage" //E \
      //XD logs tmp lancedb _crop_backup _crop_dups cookies debug faces lancedb_backup_* _pre_reset_snapshot _pre_restore_snapshot \
      //R:1 //W:1 //NFL //NDL //NJH //NJS //NP
    RC=$?
    if [ "$RC" -le 7 ]; then
      echo "  素材存储备份完成（robocopy 退出码 $RC）"
      STORAGE_OK=1
    else
      fail "素材存储备份出错（robocopy 退出码 $RC）"
    fi
  else
    cp -r "$STORAGE_DIR" "$DEST/storage"
    echo "  素材存储备份完成（cp）"
    STORAGE_OK=1
  fi
else
  fail "未找到素材存储目录（$STORAGE_DIR），跳过素材存储备份"
fi

# ── 2.1 热写入收敛：备份期间后台任务（标签分析/向量回填等）可能持续写入
#    storage/lancedb 等目录，单次复制后立即比对必然不一致（源端在变）。
#    此处做「比对 → 增量修复」循环：只重同步出现不一致的目录（robocopy
#    //MIR 增量很快），最多 REPAIR_MAX 次；全部一致则零开销直接通过。
#
#    每轮统计都会把「此时点」的源端清单冻结到 $DEST/.source_stats.json，
#    最终校验（步骤 5）以最后一份冻结清单为基准，而不是校验时刻的实时
#    源端——备份本就是时点快照语义，收敛通过后源端继续写入不应再判失败。
MISMATCH_LIST="$DEST/.mismatch_dirs"
FROZEN_STATS="$DEST/.source_stats.json"
REPAIR_MAX=5
repair_n=0
while :; do
  python - "$DEST" "$STORAGE_DIR" "$MISMATCH_LIST" "$FROZEN_STATS" <<'PYEOF'
import json
import os
import sys

dest, storage_src, out_file, stats_file = sys.argv[1:5]
# lancedb 不在此列：改由「写入锁内一致性快照」单独处理（见步骤 2.2），
# 其文件数在任务写入期间持续增长，纳入热写入收敛循环永远追不上
REQUIRED = ("images", "person_photos", "trash", "thumbnails",
            "person_thumbnails")

def stat_dir(path: str) -> dict | None:
    if not os.path.isdir(path):
        return None
    fc = tb = 0
    for root, _, files in os.walk(path):
        for fn in files:
            fp = os.path.join(root, fn)
            try:
                tb += os.path.getsize(fp)
                fc += 1
            except OSError:
                pass
    return {"files": fc, "bytes": tb}

dirs = list(REQUIRED)
vs = stat_dir(os.path.join(storage_src, "videos"))
if vs and vs["files"] > 0:
    dirs.append("videos")

storage_dest = os.path.join(dest, "storage")
mismatch: list[str] = []
stats: dict[str, dict | None] = {}
for d in dirs:
    s = stat_dir(os.path.join(storage_src, d))
    stats[d] = s
    if s is None:
        continue  # 源端本就无此目录：交由最终校验做告警，不参与修复
    t = stat_dir(os.path.join(storage_dest, d))
    if t is None or s["files"] != t["files"] or s["bytes"] != t["bytes"]:
        mismatch.append(d)

# 冻结此时点的源端统计（无论是否一致都写，供步骤 5 作比对基准）
with open(stats_file, "w", encoding="utf-8") as f:
    json.dump(stats, f, ensure_ascii=False)

if mismatch:
    with open(out_file, "w", encoding="utf-8") as f:
        f.write("\n".join(mismatch))
    print("  源/目标不一致目录: " + ", ".join(mismatch))
    sys.exit(3)
sys.exit(0)
PYEOF
  if [ $? -eq 0 ]; then
    [ "$repair_n" -gt 0 ] && echo "  热写入收敛完成（增量修复 $repair_n 次后一致）"
    break
  fi
  repair_n=$((repair_n + 1))
  if [ "$repair_n" -gt "$REPAIR_MAX" ]; then
    echo "  !!! 连续 $REPAIR_MAX 次增量修复后仍不一致：源端疑似持续写入"
    echo "      （如标签分析/AI 任务进行中）。本次备份将按校验失败处理，"
    echo "      可暂停相关任务或等其结束后再触发补备。"
    break
  fi
  echo "  检测到后台写入导致的不一致，增量修复（第 $repair_n/$REPAIR_MAX 次）..."
  while IFS= read -r d; do
    [ -z "$d" ] && continue
    if command -v robocopy >/dev/null 2>&1; then
      # /MIR 修复：同时处理「源端新增」与「源端删除」两类漂移；
      # 正在写入中的文件复制失败由下一轮重试兜底
      robocopy "$STORAGE_DIR/$d" "$DEST/storage/$d" //MIR \
        //XD logs tmp lancedb _crop_backup _crop_dups cookies debug faces lancedb_backup_* _pre_reset_snapshot _pre_restore_snapshot \
        //R:1 //W:1 //NFL //NDL //NJH //NJS //NP
      RC=$?
      if [ "$RC" -le 7 ]; then
        echo "    已重同步 $d/（robocopy 退出码 $RC）"
      else
        fail "增量修复 $d/ 失败（robocopy 退出码 $RC）"
      fi
    else
      rm -rf "$DEST/storage/$d"
      cp -r "$STORAGE_DIR/$d" "$DEST/storage/$d"
      echo "    已重同步 $d/（cp）"
    fi
  done < "$MISMATCH_LIST"
  sleep 3
done
rm -f "$MISMATCH_LIST"

# ── 2.2 lancedb 一致性快照：在「向量写入锁」（backend/app/services/vector/store.py
#    的 _vector_write_lock，所有向量写入方共享的跨进程文件锁）内复制并冻结统计，
#    保证快照不含半提交写入；锁内复制+比对必然一轮收敛（源端被锁暂停变更）。
#    其源端统计冻结到 .lancedb_stats.json，步骤 5 以它为校验基准（时点快照语义）。
echo ">>> [2.2/5] lancedb 一致性快照（向量写入锁内）..."
LANCE_STATS="$DEST/.lancedb_stats.json"
python - "$DEST" "$LANCE_STATS" "$STORAGE_DIR" <<'INNER_EOF'
import json
import os
import shutil
import sys

sys.path.insert(0, "backend")

dest, stats_file, storage_src = sys.argv[1:4]
src = os.path.join(storage_src, "lancedb")
dst = os.path.join(dest, "storage", "lancedb")

if not os.path.isdir(src):
    print("  源端无 lancedb/ 目录（向量功能未启用），跳过")
    with open(stats_file, "w", encoding="utf-8") as f:
        json.dump(None, f)
    sys.exit(0)

from app.services.vector.store import _vector_write_lock


def stat_dir(path: str) -> dict:
    fc = tb = 0
    for root, _, files in os.walk(path):
        for fn in files:
            fp = os.path.join(root, fn)
            try:
                tb += os.path.getsize(fp)
                fc += 1
            except OSError:
                pass
    return {"files": fc, "bytes": tb}


with _vector_write_lock():
    # 锁内：所有向量写入方（API/worker）都会被挡在锁外，复制期间源端不变
    if os.path.exists(dst):
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    s = stat_dir(src)
    t = stat_dir(dst)
    with open(stats_file, "w", encoding="utf-8") as f:
        json.dump(s, f)

if s != t:
    print(f"  !!! 锁内复制后仍不一致：源={s} 目标={t}（异常，请检查磁盘）")
    sys.exit(3)
print(f"  lancedb 快照完成（{s['files']} 个文件，锁内一致）")
INNER_EOF
RC=$?
if [ "$RC" -eq 0 ]; then
  :
elif [ "$RC" -eq 3 ]; then
  fail "lancedb 锁内快照不一致（异常场景）"
else
  fail "lancedb 快照失败（python 退出码 $RC；注意：锁获取需 backend 依赖可导入）"
fi
echo ""

# ── 3. 运行时配置（不进 git 的文件，保持原相对路径，便于 restore 直接拷回）──
echo ">>> [3/5] 备份运行时配置..."
for f in backend/.env backend/prompt_library.json backend/prompt_configs.json \
         backend/model_configs.json backend/prompt_versions.json backend/prompt.txt \
         web/.env.local; do
  if [ -f "$f" ]; then
    mkdir -p "$DEST/$(dirname "$f")"
    if cp "$f" "$DEST/$f"; then
      echo "  已备份 $f"
    else
      fail "备份运行时配置失败：$f"
    fi
  fi
done
echo ""

# ── 4. 记录代码版本 ──
echo ">>> [4/5] 记录代码版本..."
GIT_HEAD="$(git rev-parse HEAD 2>/dev/null || echo unknown)"
echo "$GIT_HEAD" > "$DEST/git_head.txt"
echo "  git HEAD: $GIT_HEAD"
echo ""

# ── 5. 校验 + manifest ──
echo ">>> [5/5] 校验备份并生成 manifest..."
# ── 5.5 全量哈希/双端内容校验（--verify-hash 时，优先 Rust）──
# 独立脚本内完成 hash-tree + verify-copy；Rust 二进制缺失/失败/输出异常时自动回退
# Python 实现。退出码非零只代表脚本没产出报告，主校验会再回退旧版内联哈希。
if [ "$VERIFY_HASH" -eq 1 ] && [ -d "$DEST/storage" ]; then
  echo ">>> 全量哈希校验（Rust 优先，失败回退 Python）..."
  if ! python backend/scripts/verify_backup_hashes.py \
      --src "$STORAGE_DIR" --dest "$DEST/storage" --backup-dir "$DEST" \
      --json "$DEST/.hash_verify.json"; then
    echo "  ⚠ 全量哈希校验辅助脚本执行失败（主校验将回退旧版 Python 哈希）"
  fi
fi
# ── 5.5b 抽样哈希校验（未开全量哈希时）──
# 单开一步而不是塞进下面的 inline python：校验逻辑在 backend/scripts/verify_backup_sample.py，
# 那边有单测覆盖（区分「真损坏」与「备份后源端又写」），这里只负责调用并把结果 JSON 交给 manifest。
# 注意 `|| true`：校验失败不该中断备份流程，结果会由下面的 python 转成 errors 并决定退出码。
SAMPLE_EXPECTED=0
SAMPLE_RC=0
if [ "$VERIFY_HASH" -eq 0 ] && [ "$VERIFY_SAMPLE" -gt 0 ] && [ -d "$DEST/storage" ]; then
  SAMPLE_EXPECTED=1
  echo ">>> 抽样哈希校验（${VERIFY_SAMPLE} 个文件，抓「大小相同内容不同」）..."
  # --live-source：备份是时点快照，抽样时源端新增/备份后被改写的文件不算损坏
  # 不再用 `|| true` 吞掉退出码：校验脚本崩溃/未产出 JSON 时下面会按校验失败处理
  python backend/scripts/verify_backup_sample.py --src "$STORAGE_DIR" --dest "$DEST/storage" --sample "$VERIFY_SAMPLE" --seed 0 --live-source --json "$DEST/.hash_sample.json" || SAMPLE_RC=$?
else
  echo ">>> 抽样哈希校验：跳过（已开全量哈希或抽样数为 0）"
fi
export BACKUP_SAMPLE_RC="$SAMPLE_RC"
export BACKUP_SAMPLE_EXPECTED="$SAMPLE_EXPECTED"

python - "$DEST" "$STORAGE_DIR" "$VERIFY_HASH" "$GIT_HEAD" "$STORAGE_DIR_SOURCE" "$FACE_DB_PATH" <<'PYEOF'
import hashlib
import json
import os
import sqlite3
import sys

dest, storage_src, verify_hash, git_head = sys.argv[1], sys.argv[2], sys.argv[3] == "1", sys.argv[4]
storage_src_kind = sys.argv[5]
face_db_src = sys.argv[6]
errors, warnings = [], []
# 回退到 backend/storage 时显式告警：调度器只读 manifest，stdout 无人看。
# 这条告警落进 manifest.warnings，事后校验/审计才查得出「这次备的可能不是现网那棵树」。
if storage_src_kind != "config":
    warnings.append(
        f"素材存储根未能从 app.config 解析（source={storage_src_kind}），"
        f"本次备份的是回退目录 {storage_src}"
    )

# 备份前完整性预检结果：只告警，不阻断备份（源端可能本来就有历史缺失/孤立文件）。
preflight_path = os.path.join(dest, ".integrity_preflight.json")
integrity_preflight = None
if os.path.exists(preflight_path):
    try:
        with open(preflight_path, encoding="utf-8") as f:
            integrity_preflight = json.load(f)
    except (OSError, ValueError):
        integrity_preflight = None
if integrity_preflight is None:
    warnings.append("备份前完整性预检未生成（Rust/Python 预检失败），本次备份未记录源端完整性快照")
else:
    if integrity_preflight.get("missing_count", 0):
        warnings.append(
            f"备份前预检发现 {integrity_preflight['missing_count']} 个缺失文件"
            "（数据库有记录但源端文件不存在）"
        )
    if integrity_preflight.get("orphan_count", 0):
        warnings.append(
            f"备份前预检发现 {integrity_preflight['orphan_count']} 个孤立文件，"
            f"约 {integrity_preflight.get('orphan_total_size_bytes', 0)} 字节"
        )
    if integrity_preflight.get("trash_invariant_count", 0):
        warnings.append(
            f"备份前预检发现 {integrity_preflight['trash_invariant_count']} 条垃圾桶不变量违规"
        )
    if integrity_preflight.get("verify_hash"):
        if integrity_preflight.get("size_mismatch_count", 0):
            warnings.append(
                f"备份前深度预检发现 {integrity_preflight['size_mismatch_count']} 个文件大小与 DB 不一致"
            )
        if integrity_preflight.get("hash_mismatch_count", 0):
            warnings.append(
                f"备份前深度预检发现 {integrity_preflight['hash_mismatch_count']} 个文件 SHA-256 与 DB 不一致"
            )

# 5.1 数据库完整性
db_path = os.path.join(dest, "fashion_inspo.db")
counts: dict[str, int | None] = {}
if os.path.exists(db_path):
    con = sqlite3.connect(db_path)
    try:
        ic = con.execute("PRAGMA integrity_check").fetchone()[0]
        if ic != "ok":
            errors.append(f"integrity_check 返回 {ic!r}")
        for t in ("inspirations", "tags", "inspiration_tags", "bloggers",
                  "models", "audit_logs", "ai_analysis_log", "task_queue"):
            try:
                counts[t] = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            except sqlite3.Error:
                counts[t] = None
    finally:
        con.close()
else:
    errors.append("fashion_inspo.db 缺失")

# 5.2 SQL 明文内存试导，确保可导入
sql_path = os.path.join(dest, "fashion_inspo.sql")
if not os.path.exists(sql_path) or os.path.getsize(sql_path) == 0:
    errors.append("fashion_inspo.sql 缺失或为空")
else:
    with open(sql_path, encoding="utf-8") as f:
        sql_text = f.read()
    if "CREATE TABLE" not in sql_text:
        errors.append("fashion_inspo.sql 缺少 CREATE TABLE")
    else:
        try:
            mem = sqlite3.connect(":memory:")
            mem.executescript(sql_text)
            mem.close()
        except sqlite3.Error as e:
            errors.append(f"SQL 内存试导失败: {e}")

# 5.3 必备目录：与「冻结源端清单」比对（而非校验时刻的实时源端）。
# 备份是时点快照：以复制收敛完成时刻的源端统计为基准，之后后台任务
# 继续写入源端属正常现象，不应判备份失败（热写入收敛见步骤 2.1）。
# lancedb 不在此列：改由「写入锁内一致性快照」单独处理（见步骤 2.2），
# 其文件数在任务写入期间持续增长，纳入热写入收敛循环永远追不上
REQUIRED = ("images", "person_photos", "trash", "thumbnails",
            "person_thumbnails")

def stat_dir(path: str) -> dict | None:
    if not os.path.isdir(path):
        return None
    fc = tb = 0
    for root, _, files in os.walk(path):
        for fn in files:
            fp = os.path.join(root, fn)
            try:
                tb += os.path.getsize(fp)
                fc += 1
            except OSError:
                pass
    return {"files": fc, "bytes": tb}

def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

storage_dest = os.path.join(dest, "storage")
frozen_path = os.path.join(dest, ".source_stats.json")
frozen: dict | None = None
if os.path.exists(frozen_path):
    try:
        with open(frozen_path, encoding="utf-8") as f:
            frozen = json.load(f)
    except (OSError, ValueError):
        frozen = None

dir_stats: dict[str, dict] = {}
if not os.path.isdir(storage_dest):
    # 未复制 storage：步骤 2 已 fail（未找到 backend/storage），此处仅跳过目录比对
    pass
elif frozen is None:
    errors.append("缺少源端统计快照 .source_stats.json（复制收敛步骤未运行）")
else:
    for d, fs in frozen.items():
        if fs is None:
            warnings.append(f"源端无 {d}/ 目录（跳过）")
            continue
        t = stat_dir(os.path.join(storage_dest, d))
        dir_stats[d] = {"source": fs, "dest": t}
        if t is None:
            errors.append(f"目标缺少必备目录 {d}/")
        elif fs["files"] != t["files"] or fs["bytes"] != t["bytes"]:
            errors.append(f"{d}/ 文件数或字节数不一致：源={fs} 目标={t}")
    # 冻结清单已并入 manifest，清理临时文件
    try:
        os.remove(frozen_path)
    except OSError:
        pass

# 5.4 lancedb：以「写入锁内快照时刻」冻结的源端统计为基准校验目标副本
lance_stats_path = os.path.join(dest, ".lancedb_stats.json")
if os.path.exists(lance_stats_path):
    try:
        with open(lance_stats_path, encoding="utf-8") as f:
            lance_frozen = json.load(f)
    except (OSError, ValueError):
        lance_frozen = None
    if lance_frozen is not None:
        t = stat_dir(os.path.join(storage_dest, "lancedb"))
        dir_stats["lancedb"] = {"source": lance_frozen, "dest": t}
        if t is None:
            errors.append("目标缺少 lancedb/")
        elif lance_frozen["files"] != t["files"] or lance_frozen["bytes"] != t["bytes"]:
            errors.append(
                f"lancedb/ 文件数或字节数不一致：源={lance_frozen} 目标={t}"
            )
    try:
        os.remove(lance_stats_path)
    except OSError:
        pass

# 5.4 配置文件：backend/.env 必须在（配置按原相对路径保存）
if not os.path.exists(os.path.join(dest, "backend", ".env")):
    errors.append("backend/.env 未备份")
else:
    for cfg in ("backend/prompt_library.json", "backend/prompt_configs.json",
                "backend/model_configs.json", "backend/prompt_versions.json",
                "backend/prompt.txt", "web/.env.local"):
        if not os.path.exists(os.path.join(dest, cfg)):
            warnings.append(f"{cfg} 未备份（可能本就不存在）")

# 5.4b 人脸库（face-service）：存在性 / 大小 / integrity / 行数写进 manifest。
# 源端存在但备份缺失 = 备份不完整（判失败）；源端不存在 = 未部署，告警不判失败。
face_info: dict = {"present": False, "snapshot": "face-service/face_service.db"}
face_snapshot = os.path.join(dest, "face-service", "face_service.db")
if os.path.exists(face_snapshot):
    face_con = sqlite3.connect(face_snapshot)
    try:
        face_ic = face_con.execute("PRAGMA integrity_check").fetchone()[0]
        face_counts: dict[str, int | None] = {}
        for t in ("face_persons",):
            try:
                face_counts[t] = face_con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            except sqlite3.Error:
                face_counts[t] = None
    finally:
        face_con.close()
    face_info = {
        "present": True,
        "snapshot": "face-service/face_service.db",
        "size": os.path.getsize(face_snapshot),
        "integrity": face_ic,
        "table_counts": face_counts,
    }
    if face_ic != "ok":
        errors.append(f"face_service.db integrity_check 返回 {face_ic!r}")
elif os.path.exists(face_db_src):
    errors.append("源端存在 face-service/face_service.db，但备份中缺失（步骤 1.1 未产出快照）")
else:
    warnings.append("未备份人脸库（face-service 未部署或库不存在），恢复后人脸注册数据为空")

# 5.5 可选：全量 SHA-256 + 双端内容校验
# 报告由 backend/scripts/verify_backup_hashes.py 产出（Rust hash-tree/verify-copy 优先，
# 失败自动回退 Python）。这里收录 hashes（保持原 manifest 结构）、把缺失/损坏转成
# errors，并把摘要写入 manifest.hash_verify。
hashes: dict[str, str] = {}
hash_verify: dict | None = None
if verify_hash:
    verify_report_path = os.path.join(dest, ".hash_verify.json")
    verify_report = None
    if os.path.exists(verify_report_path):
        try:
            with open(verify_report_path, encoding="utf-8") as f:
                verify_report = json.load(f)
        except (OSError, ValueError):
            verify_report = None
        try:
            os.remove(verify_report_path)
        except OSError:
            pass
    if isinstance(verify_report, dict):
        raw_hashes = verify_report.get("hashes")
        if isinstance(raw_hashes, dict):
            hashes = {
                str(k): str(v)
                for k, v in raw_hashes.items()
                if isinstance(k, str) and isinstance(v, str)
            }
        else:
            warnings.append("全量哈希校验报告缺少 hashes 字段")
        for w in verify_report.get("warnings") or []:
            warnings.append(str(w))
        verify_info = verify_report.get("verify")
        if isinstance(verify_info, dict):
            for rel in verify_info.get("corrupt") or []:
                errors.append(
                    f"全量哈希不一致（大小相同内容不同，疑似静默损坏）：{rel}"
                )
            for rel in verify_info.get("missing") or []:
                errors.append(f"全量哈希校验发现备份端缺失：{rel}")
            for err in verify_info.get("errors") or []:
                if isinstance(err, dict):
                    errors.append(
                        f"全量哈希校验读取失败 {err.get('path', '')}: {err.get('error', '')}"
                    )
                else:
                    errors.append(f"全量哈希校验读取失败：{err}")
            if not verify_info.get("ok", False) and not (
                verify_info.get("missing_count")
                or verify_info.get("corrupt_count")
                or verify_info.get("error_count")
            ):
                errors.append("全量哈希校验未通过（详见 manifest.hash_verify）")
        elif verify_report.get("verify_engine") not in (None, "none"):
            warnings.append("全量哈希校验报告缺少 verify 结果（详见 manifest.hash_verify）")
        hash_verify = {
            "hash_engine": verify_report.get("hash_engine"),
            "verify_engine": verify_report.get("verify_engine"),
            "verify": verify_info,
            "warnings": verify_report.get("warnings") or [],
            "elapsed_ms": verify_report.get("elapsed_ms"),
        }
    else:
        warnings.append(
            "全量哈希校验辅助脚本未产出报告，回退旧版 Python 全量哈希（未与源端比对）"
        )
        for d in dir_stats:
            ddir = os.path.join(storage_dest, d)
            if not os.path.isdir(ddir):
                continue
            for root, _, files in os.walk(ddir):
                for fn in files:
                    fp = os.path.join(root, fn)
                    rel = os.path.relpath(fp, storage_dest).replace("\\", "/")
                    try:
                        hashes[rel] = sha256_file(fp)
                    except OSError as e:
                        warnings.append(f"哈希计算失败 {rel}: {e}")

# 5.5b 抽样哈希（未开全量哈希时）
# 为什么单开一步而不是塞进下面的 inline python：校验逻辑放 backend/scripts/verify_backup_sample.py，
# 那边有单测覆盖（区分「真损坏」与「备份后源端又写」），这里只负责调用与收录结果。
hash_sample: dict | None = None
sample_json = os.path.join(dest, ".hash_sample.json")
if os.path.exists(sample_json):
    try:
        with open(sample_json, encoding="utf-8") as f:
            hash_sample = json.load(f)
    except (OSError, ValueError):
        hash_sample = None
    try:
        os.remove(sample_json)
    except OSError:
        pass
if hash_sample:
    for rel in hash_sample.get("corrupt", []):
        errors.append(f"抽样哈希不一致（大小相同内容不同，疑似静默损坏）：{rel}")
    for rel in hash_sample.get("missing", []):
        errors.append(f"抽样文件在备份端缺失：{rel}")
elif os.environ.get("BACKUP_SAMPLE_EXPECTED") == "1":
    errors.append(
        "抽样哈希校验未产出报告（verify_backup_sample.py 退出码 "
        f"{os.environ.get('BACKUP_SAMPLE_RC', '?')}），本次备份未完成抽样校验"
    )

# 5.6 写 manifest
manifest = {
    "timestamp": os.path.basename(dest),
    "git_head": git_head,
    "storage_dir": storage_src,
    "storage_dir_source": storage_src_kind,
    "db_size": os.path.getsize(db_path) if os.path.exists(db_path) else 0,
    "sql_size": os.path.getsize(sql_path) if os.path.exists(sql_path) else 0,
    "table_counts": counts,
    "face_service_db": face_info,
    "integrity_preflight": integrity_preflight,
    "dir_stats": dir_stats,
    "verify_hash": verify_hash,
    "hash_sample": hash_sample,
    "hash_verify": hash_verify,
    "hashes": hashes,
    "warnings": warnings,
}
with open(os.path.join(dest, "manifest.json"), "w", encoding="utf-8") as f:
    json.dump(manifest, f, ensure_ascii=False, indent=2)

print(f"  关键表行数: {{{', '.join(f'{k}={v}' for k,v in counts.items() if v is not None)}}}")
if face_info["present"]:
    print(
        f"  人脸库: {face_info['table_counts']} "
        f"size={face_info['size']}B integrity={face_info['integrity']}"
    )
else:
    print("  人脸库: 未备份（face-service 未部署或库不存在）")
if hash_verify:
    hv = hash_verify.get("verify") or {}
    print(
        f"  全量哈希校验: hash_engine={hash_verify.get('hash_engine')} "
        f"verify_engine={hash_verify.get('verify_engine')} "
        f"checked={hv.get('checked', 0)}/{hv.get('total', 0)} "
        f"missing={hv.get('missing_count', 0)} "
        f"source_only={hv.get('source_only_count', 0)} "
        f"corrupt={hv.get('corrupt_count', 0)} "
        f"changed={hv.get('changed_count', 0)}"
    )
for w in warnings:
    print(f"  告警: {w}")
if errors:
    print("  校验失败:")
    for e in errors:
        print(f"    - {e}")
    sys.exit(2)
print("  校验通过，manifest.json 已生成")
PYEOF
[ $? -ne 0 ] && fail "备份校验未通过"
echo ""

# ── 标记 + 汇总 ──
if [ "$BACKUP_FAILED" -ne 0 ]; then
  echo "$(date '+%Y-%m-%d %H:%M:%S') FAILED" > "$DEST/FAILED"
  echo "=============================================="
  echo "  备份失败（详见 $DEST/backup.log）"
  echo "=============================================="
  exit 2
fi

echo "$(date '+%Y-%m-%d %H:%M:%S') SUCCESS git=$GIT_HEAD" > "$DEST/SUCCESS"
echo "=============================================="
echo "  备份完成"
echo "=============================================="
echo "备份位置: $DEST"
du -sh "$DEST" 2>/dev/null | sed 's/^/总大小: /'
echo "SUCCESS 标记已写入。"
echo ""

# ── rotation（仅成功后执行）：成功备份保留最近 KEEP_COUNT 份，失败备份另留 3 份 ──
echo ">>> 清理旧备份（成功备份保留最近 ${KEEP_COUNT} 份，失败备份另留 3 份）..."
python "$PROJECT_ROOT/backend/scripts/backup_retention.py" "$TARGET_ROOT" "$KEEP_COUNT"
if [ $? -ne 0 ]; then
  echo "⚠ 保留策略执行失败（备份本身已成功，请检查备份目录权限）"
fi

echo ""
echo "提醒：本备份含 .env（密钥），请勿放入未加密的网盘/公共位置。"
exit 0
