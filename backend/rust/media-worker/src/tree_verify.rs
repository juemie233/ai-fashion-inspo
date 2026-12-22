//! 目录树并行哈希与双目录全量比对。
//!
//! - `hash-tree`：并行计算 root（或指定一级目录）下所有文件的 SHA-256，
//!   输出 `hashes: {相对路径: 小写十六进制}`，可直接并入备份 `manifest.json`。
//! - `verify-copy`：并行对比源端与目标端的相对路径、大小、SHA-256，输出
//!   `missing / changed / corrupt / extra / size_mismatches / errors` 报告。
//!
//! 约定：只读、不连数据库、不删除/移动任何文件；单文件读取/哈希失败记录在
//! `errors` 中而不是静默跳过，由调用方决定是否回退 Python 实现。

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io;
use std::path::{Component, Path, PathBuf};
use std::time::Instant;

use anyhow::{bail, Context, Result};
use rayon::prelude::*;
use serde::Serialize;
use walkdir::WalkDir;

/// 形如 `C:` / `C:/abs` 的 Windows 盘符路径（Linux 上 `Path::is_absolute`
/// 不会识别它们，但备份校验的安全口径必须跨平台一致）。
fn looks_like_windows_drive_path(raw: &str) -> bool {
    let bytes = raw.as_bytes();
    bytes.len() >= 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':'
}

/// 目录项类型前缀（`logs` 等）；相对路径按 `Normal` 组件重新拼接，统一用 `/`。
fn normalize_relative(raw: &str) -> Option<String> {
    // 跨平台拒绝绝对路径：Windows 盘符（C:/、C:\、C:foo）在 Linux 上会被
    // Path::is_absolute 判为相对路径，但备份校验的口径必须两端一致（CI
    // ubuntu 曾因此漏过 C:/abs 用例）。同时拒绝 Unix/Windows 根前缀。
    if raw.starts_with('/') || raw.starts_with('\\') || looks_like_windows_drive_path(raw) {
        return None;
    }
    let path = Path::new(raw);
    if path.is_absolute() {
        return None;
    }
    let mut parts: Vec<&str> = Vec::new();
    for component in path.components() {
        match component {
            Component::Normal(part) => parts.push(part.to_str()?),
            Component::CurDir => {}
            _ => return None,
        }
    }
    if parts.is_empty() {
        return None;
    }
    Some(parts.join("/"))
}

/// 解析 `--dirs` 逗号列表；`--dirs` 省略时表示扫描整个根目录。
fn parse_dirs(raw: Option<&str>) -> Result<Vec<String>> {
    let Some(raw) = raw else {
        return Ok(Vec::new());
    };
    let mut dirs = Vec::new();
    let mut seen = BTreeSet::new();
    for token in raw.split(',').map(str::trim).filter(|s| !s.is_empty()) {
        let Some(normalized) = normalize_relative(token) else {
            bail!("非法目录（只接受根目录内的相对路径）：{token}");
        };
        if seen.insert(normalized.clone()) {
            dirs.push(normalized);
        }
    }
    if dirs.is_empty() {
        bail!("--dirs 不能为空");
    }
    Ok(dirs)
}

/// 排除规则：支持精确目录名与结尾 `*` 前缀通配（仅匹配路径组件）。
#[derive(Clone, Debug, PartialEq, Eq)]
enum ExcludeRule {
    Exact(String),
    Prefix(String),
}

/// 解析 `--exclude-dirs` 逗号列表（空列表表示不排除）。
fn parse_excludes(raw: Option<&str>) -> Result<(Vec<String>, Vec<ExcludeRule>)> {
    let Some(raw) = raw else {
        return Ok((Vec::new(), Vec::new()));
    };
    let mut tokens_out = Vec::new();
    let mut rules = Vec::new();
    for token in raw.split(',').map(str::trim).filter(|s| !s.is_empty()) {
        if token == "."
            || token == ".."
            || token.contains('/')
            || token.contains('\\')
            || (token.contains('*') && !token.ends_with('*'))
        {
            bail!("非法排除目录：{token}");
        }
        if let Some(prefix) = token.strip_suffix('*') {
            if prefix.is_empty() {
                bail!("非法排除通配：{token}");
            }
            rules.push(ExcludeRule::Prefix(prefix.to_owned()));
        } else {
            rules.push(ExcludeRule::Exact(token.to_owned()));
        }
        tokens_out.push(token.to_owned());
    }
    Ok((tokens_out, rules))
}

fn is_excluded_dir_name(name: &str, rules: &[ExcludeRule]) -> bool {
    rules.iter().any(|rule| match rule {
        ExcludeRule::Exact(expected) => name == expected,
        ExcludeRule::Prefix(prefix) => name.starts_with(prefix),
    })
}

fn ensure_dir(path: &Path, label: &str) -> Result<()> {
    let metadata =
        fs::metadata(path).with_context(|| format!("{label}不存在：{}", path.display()))?;
    if !metadata.is_dir() {
        bail!("{label}不是目录：{}", path.display());
    }
    Ok(())
}

#[derive(Debug, Serialize)]
struct FileError {
    path: String,
    error: String,
}

#[derive(Serialize)]
struct HashTreeReport {
    root: String,
    /// 显式限定的目录列表；空表示扫描整个根目录。
    dirs: Vec<String>,
    files: usize,
    bytes: u64,
    hashes: BTreeMap<String, String>,
    errors: Vec<FileError>,
    elapsed_ms: u128,
}

#[derive(Debug, Serialize)]
struct SizeMismatchEntry {
    path: String,
    src_size: u64,
    dest_size: u64,
}

#[derive(Serialize)]
struct VerifyCopyReport {
    src_root: String,
    dest_root: String,
    dirs: Vec<String>,
    excluded_dirs: Vec<String>,
    live_source: bool,
    total: usize,
    dest_files: usize,
    checked: usize,
    bytes_hashed: u64,
    missing: Vec<String>,
    source_only: Vec<String>,
    changed: Vec<String>,
    corrupt: Vec<String>,
    extra: Vec<String>,
    size_mismatches: Vec<SizeMismatchEntry>,
    errors: Vec<FileError>,
    ok: bool,
    elapsed_ms: u128,
}

/// 扫描目录树，返回 `相对路径 -> 绝对/原始根路径`（BTreeMap 保证确定性顺序）。
fn collect_files(
    root: &Path,
    dirs: &[String],
    excludes: &[ExcludeRule],
    errors: &mut Vec<FileError>,
) -> BTreeMap<String, PathBuf> {
    let bases: Vec<PathBuf> = if dirs.is_empty() {
        vec![root.to_path_buf()]
    } else {
        dirs.iter().map(|dir| root.join(dir)).collect()
    };
    let mut files = BTreeMap::new();
    for base in bases {
        if !base.is_dir() {
            continue;
        }
        let walker = WalkDir::new(&base)
            .follow_links(false)
            .into_iter()
            .filter_entry(|entry| {
                if entry.depth() == 0 || !entry.file_type().is_dir() {
                    return true;
                }
                let name = entry.file_name().to_string_lossy();
                !is_excluded_dir_name(&name, excludes)
            });
        for entry in walker {
            let entry = match entry {
                Ok(entry) => entry,
                Err(err) => {
                    let path = err
                        .path()
                        .and_then(|p| p.strip_prefix(root).ok())
                        .map(|p| p.to_string_lossy().replace('\\', "/"))
                        .unwrap_or_default();
                    errors.push(FileError {
                        path,
                        error: format!("遍历目录失败：{err}"),
                    });
                    continue;
                }
            };
            if !entry.file_type().is_file() {
                continue;
            }
            let Ok(rel) = entry.path().strip_prefix(root) else {
                errors.push(FileError {
                    path: entry.path().to_string_lossy().into_owned(),
                    error: "文件路径不在扫描根目录内".to_owned(),
                });
                continue;
            };
            files.insert(rel.to_string_lossy().replace('\\', "/"), entry.into_path());
        }
    }
    files
}

fn build_hash_tree(root: &Path, dirs_raw: Option<&str>) -> Result<HashTreeReport> {
    let started = Instant::now();
    ensure_dir(root, "扫描根目录")?;
    let dirs = parse_dirs(dirs_raw)?;
    let mut errors = Vec::new();
    let files = collect_files(root, &dirs, &[], &mut errors);

    let entries: Vec<(String, PathBuf)> = files.into_iter().collect();
    let outcomes: Vec<std::result::Result<(String, String, u64), FileError>> = entries
        .par_iter()
        .map(|(rel, path)| match crate::sha256_file(path) {
            Ok((sha256, bytes)) => Ok((rel.clone(), sha256, bytes)),
            Err(err) => Err(FileError {
                path: rel.clone(),
                error: format!("计算哈希失败：{err:#}"),
            }),
        })
        .collect();

    let mut hashes = BTreeMap::new();
    let mut bytes = 0_u64;
    for outcome in outcomes {
        match outcome {
            Ok((rel, sha256, read_bytes)) => {
                hashes.insert(rel, sha256);
                bytes += read_bytes;
            }
            Err(err) => errors.push(err),
        }
    }
    errors.sort_by(|a, b| a.path.cmp(&b.path).then(a.error.cmp(&b.error)));

    Ok(HashTreeReport {
        root: root.to_string_lossy().into_owned(),
        dirs,
        files: hashes.len(),
        bytes,
        hashes,
        errors,
        elapsed_ms: started.elapsed().as_millis(),
    })
}

enum CompareOutcome {
    Missing(String),
    SourceOnly(String),
    SizeMismatch {
        path: String,
        src_size: u64,
        dest_size: u64,
    },
    /// 同大小哈希不同，但 `--live-source` 且源端 mtime 晚于目标端：
    /// 视为备份生成后源端又被改写，非静默损坏。
    SourceChanged {
        path: String,
        bytes: u64,
    },
    HashMismatch {
        path: String,
        bytes: u64,
    },
    /// 源端文件在扫描后消失（`--live-source` 时归入 extra）。
    SourceVanished(String),
    Matched {
        bytes: u64,
    },
    Error(FileError),
}

fn is_not_found(err: &anyhow::Error) -> bool {
    err.chain().any(|cause| {
        cause
            .downcast_ref::<io::Error>()
            .is_some_and(|io_err| io_err.kind() == io::ErrorKind::NotFound)
    })
}

fn compare_file(rel: &str, src_path: &Path, dest_path: &Path, live_source: bool) -> CompareOutcome {
    let src_meta = match fs::metadata(src_path) {
        Ok(meta) => meta,
        Err(err) if live_source && err.kind() == io::ErrorKind::NotFound => {
            return CompareOutcome::SourceVanished(rel.to_owned())
        }
        Err(err) => {
            return CompareOutcome::Error(FileError {
                path: rel.to_owned(),
                error: format!("读取源端文件大小失败：{err}"),
            })
        }
    };
    let dest_meta = match fs::metadata(dest_path) {
        Ok(meta) => meta,
        Err(err) => {
            return CompareOutcome::Error(FileError {
                path: rel.to_owned(),
                error: format!("读取目标端文件大小失败：{err}"),
            })
        }
    };
    let (src_size, dest_size) = (src_meta.len(), dest_meta.len());
    if src_size != dest_size {
        return CompareOutcome::SizeMismatch {
            path: rel.to_owned(),
            src_size,
            dest_size,
        };
    }
    let src_modified = src_meta.modified().ok();
    let dest_modified = dest_meta.modified().ok();
    let src_hash = match crate::sha256_file(src_path) {
        Ok((sha256, bytes)) => (sha256, bytes),
        Err(err) if live_source && is_not_found(&err) => {
            return CompareOutcome::SourceVanished(rel.to_owned())
        }
        Err(err) => {
            return CompareOutcome::Error(FileError {
                path: rel.to_owned(),
                error: format!("计算源端哈希失败：{err:#}"),
            })
        }
    };
    let dest_hash = match crate::sha256_file(dest_path) {
        Ok((sha256, bytes)) => (sha256, bytes),
        Err(err) => {
            return CompareOutcome::Error(FileError {
                path: rel.to_owned(),
                error: format!("计算目标端哈希失败：{err:#}"),
            })
        }
    };
    let bytes = src_hash.1 + dest_hash.1;
    if src_hash.0 == dest_hash.0 {
        CompareOutcome::Matched { bytes }
    } else if live_source
        && matches!(
            (src_modified, dest_modified),
            (Some(src_time), Some(dest_time)) if src_time > dest_time
        )
    {
        CompareOutcome::SourceChanged {
            path: rel.to_owned(),
            bytes,
        }
    } else {
        CompareOutcome::HashMismatch {
            path: rel.to_owned(),
            bytes,
        }
    }
}

fn build_verify_copy(
    src: &Path,
    dest: &Path,
    dirs_raw: Option<&str>,
    exclude_raw: Option<&str>,
    live_source: bool,
) -> Result<VerifyCopyReport> {
    let started = Instant::now();
    ensure_dir(src, "源端目录")?;
    ensure_dir(dest, "目标端目录")?;
    let dirs = parse_dirs(dirs_raw)?;
    let (excluded_dirs, excludes) = parse_excludes(exclude_raw)?;

    let mut errors = Vec::new();
    let src_files = collect_files(src, &dirs, &excludes, &mut errors);
    let dest_files = collect_files(dest, &dirs, &excludes, &mut errors);

    let entries: Vec<(String, PathBuf)> = src_files
        .iter()
        .map(|(rel, p)| (rel.clone(), p.clone()))
        .collect();
    let outcomes: Vec<CompareOutcome> = entries
        .par_iter()
        .map(|(rel, src_path)| match dest_files.get(rel) {
            None if live_source => CompareOutcome::SourceOnly(rel.clone()),
            None => CompareOutcome::Missing(rel.clone()),
            Some(dest_path) => compare_file(rel, src_path, dest_path, live_source),
        })
        .collect();

    let mut missing = Vec::new();
    let mut source_only = Vec::new();
    let mut changed = Vec::new();
    let mut corrupt = Vec::new();
    let mut extra: Vec<String> = dest_files
        .keys()
        .filter(|rel| !src_files.contains_key(*rel))
        .cloned()
        .collect();
    let mut size_mismatches = Vec::new();
    let mut checked = 0_usize;
    let mut bytes_hashed = 0_u64;
    for outcome in outcomes {
        match outcome {
            CompareOutcome::Missing(path) => missing.push(path),
            CompareOutcome::SourceOnly(path) => source_only.push(path),
            CompareOutcome::SizeMismatch {
                path,
                src_size,
                dest_size,
            } => {
                if live_source {
                    changed.push(path.clone());
                }
                size_mismatches.push(SizeMismatchEntry {
                    path,
                    src_size,
                    dest_size,
                });
            }
            CompareOutcome::SourceChanged { path, bytes } => {
                changed.push(path);
                bytes_hashed += bytes;
            }
            CompareOutcome::HashMismatch { path, bytes } => {
                corrupt.push(path);
                bytes_hashed += bytes;
            }
            CompareOutcome::SourceVanished(path) => extra.push(path),
            CompareOutcome::Matched { bytes } => {
                checked += 1;
                bytes_hashed += bytes;
            }
            CompareOutcome::Error(err) => errors.push(err),
        }
    }
    extra.sort();
    errors.sort_by(|a, b| a.path.cmp(&b.path).then(a.error.cmp(&b.error)));

    let ok = errors.is_empty()
        && missing.is_empty()
        && corrupt.is_empty()
        && (live_source || size_mismatches.is_empty());

    Ok(VerifyCopyReport {
        src_root: src.to_string_lossy().into_owned(),
        dest_root: dest.to_string_lossy().into_owned(),
        dirs,
        excluded_dirs,
        live_source,
        total: src_files.len(),
        dest_files: dest_files.len(),
        checked,
        bytes_hashed,
        missing,
        source_only,
        changed,
        corrupt,
        extra,
        size_mismatches,
        errors,
        ok,
        elapsed_ms: started.elapsed().as_millis(),
    })
}

fn write_report<T: Serialize>(report: &T, output: Option<&Path>) -> Result<()> {
    if let Some(output) = output {
        if let Some(parent) = output.parent() {
            if !parent.as_os_str().is_empty() {
                fs::create_dir_all(parent)
                    .with_context(|| format!("创建报告目录失败：{}", parent.display()))?;
            }
        }
        let json = serde_json::to_string_pretty(report).context("序列化报告失败")?;
        fs::write(output, format!("{json}\n"))
            .with_context(|| format!("写报告失败：{}", output.display()))?;
        Ok(())
    } else {
        crate::print_json(report)
    }
}

/// `hash-tree` 子命令入口：结果写 `--output` 或 stdout。
pub fn run_hash_tree(root: &Path, dirs_raw: Option<&str>, output: Option<&Path>) -> Result<()> {
    let report = build_hash_tree(root, dirs_raw)?;
    write_report(&report, output)
}

/// `verify-copy` 子命令入口：结果写 `--output` 或 stdout。
pub fn run_verify_copy(
    src: &Path,
    dest: &Path,
    dirs_raw: Option<&str>,
    exclude_raw: Option<&str>,
    live_source: bool,
    output: Option<&Path>,
) -> Result<()> {
    let report = build_verify_copy(src, dest, dirs_raw, exclude_raw, live_source)?;
    write_report(&report, output)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{Duration, SystemTime, UNIX_EPOCH};

    fn temp_dir(prefix: &str) -> PathBuf {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path = std::env::temp_dir().join(format!("{prefix}-{stamp}"));
        fs::create_dir_all(&path).unwrap();
        path
    }

    fn write_file(root: &Path, rel: &str, bytes: &[u8]) {
        let path = root.join(rel);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, bytes).unwrap();
    }

    #[test]
    fn rejects_unsafe_dirs_and_excludes() {
        assert!(parse_dirs(Some("../etc")).is_err());
        assert!(parse_dirs(Some("/abs")).is_err());
        assert!(parse_dirs(Some("\\abs")).is_err());
        assert!(parse_dirs(Some("C:/abs")).is_err());
        assert!(parse_dirs(Some("C:\\abs")).is_err());
        assert!(parse_dirs(Some("C:relative")).is_err());
        assert!(parse_dirs(Some("")).is_err());
        assert!(parse_excludes(Some("a/b")).is_err());
        assert!(parse_excludes(Some("*")).is_err());
        let (_, rules) = parse_excludes(Some("logs,lancedb_backup_*,tmp")).unwrap();
        assert!(is_excluded_dir_name("logs", &rules));
        assert!(is_excluded_dir_name("lancedb_backup_2026", &rules));
        assert!(!is_excluded_dir_name("images", &rules));
    }

    #[test]
    fn hash_tree_hashes_only_selected_dirs_and_reports_missing_skip() {
        let root = temp_dir("tree-verify-hash-tree");
        write_file(&root, "images/a.txt", b"abc");
        write_file(&root, "thumbnails/b.txt", b"hello");
        let report = build_hash_tree(&root, Some("images,missing")).unwrap();
        assert_eq!(report.files, 1);
        assert_eq!(report.bytes, 3);
        assert_eq!(
            report.hashes.get("images/a.txt").map(String::as_str),
            Some("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
        );
        assert!(!report.hashes.contains_key("thumbnails/b.txt"));
        assert!(report.errors.is_empty());
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn verify_copy_classifies_missing_corrupt_changed_extra() {
        let base = temp_dir("tree-verify-copy");
        let src = base.join("src");
        let dest = base.join("dest");
        write_file(&src, "images/good.bin", b"good");
        write_file(&dest, "images/good.bin", b"good");
        write_file(&src, "images/corrupt.bin", b"same");
        write_file(&dest, "images/corrupt.bin", b"SAME");
        write_file(&src, "images/changed.bin", b"new");
        write_file(&dest, "images/changed.bin", b"old!");
        write_file(&src, "images/missing.bin", b"x");
        write_file(&dest, "images/extra.bin", b"y");

        let live = build_verify_copy(&src, &dest, Some("images"), None, true).unwrap();
        assert!(!live.ok);
        assert_eq!(live.checked, 1);
        assert_eq!(live.corrupt, vec!["images/corrupt.bin"]);
        assert_eq!(live.changed, vec!["images/changed.bin"]);
        assert!(live.missing.is_empty());
        assert_eq!(live.source_only, vec!["images/missing.bin"]);
        assert_eq!(live.extra, vec!["images/extra.bin"]);
        assert_eq!(live.size_mismatches.len(), 1);

        let strict = build_verify_copy(&src, &dest, Some("images"), None, false).unwrap();
        assert!(!strict.ok);
        assert!(strict.changed.is_empty());
        assert_eq!(strict.missing, vec!["images/missing.bin"]);
        assert!(strict.source_only.is_empty());
        // 非 live_source 时大小不一致也判失败
        let only_size = base.join("src2");
        let dest2 = base.join("dest2");
        write_file(&only_size, "images/a.bin", b"new");
        write_file(&dest2, "images/a.bin", b"old!");
        let strict_only =
            build_verify_copy(&only_size, &dest2, Some("images"), None, false).unwrap();
        assert!(!strict_only.ok);
        assert_eq!(strict_only.checked, 0);
        let _ = fs::remove_dir_all(base);
    }

    #[test]
    fn verify_copy_live_source_treats_newer_same_size_file_as_changed() {
        let base = temp_dir("tree-verify-mtime");
        let src = base.join("src");
        let dest = base.join("dest");
        write_file(&src, "images/live.bin", b"aaaa");
        write_file(&dest, "images/live.bin", b"bbbb");
        let future = SystemTime::now() + Duration::from_secs(3600);
        fs::OpenOptions::new()
            .write(true)
            .open(src.join("images/live.bin"))
            .unwrap()
            .set_modified(future)
            .unwrap();

        let live = build_verify_copy(&src, &dest, Some("images"), None, true).unwrap();
        assert!(live.ok);
        assert_eq!(live.changed, vec!["images/live.bin"]);
        assert!(live.corrupt.is_empty());

        let strict = build_verify_copy(&src, &dest, Some("images"), None, false).unwrap();
        assert!(!strict.ok);
        assert_eq!(strict.corrupt, vec!["images/live.bin"]);
        assert!(strict.changed.is_empty());
        let _ = fs::remove_dir_all(base);
    }

    #[test]
    fn verify_copy_skips_excluded_dirs_and_prefixes() {
        let base = temp_dir("tree-verify-exclude");
        let src = base.join("src");
        let dest = base.join("dest");
        write_file(&src, "images/a.bin", b"good");
        write_file(&dest, "images/a.bin", b"good");
        write_file(&src, "logs/a.log", b"x");
        write_file(&src, "lancedb_backup_1/a.bin", b"x");
        write_file(&src, "lancedb/a.bin", b"x");

        let report = build_verify_copy(
            &src,
            &dest,
            None,
            Some("logs,lancedb,lancedb_backup_*"),
            true,
        )
        .unwrap();
        assert!(report.ok);
        assert_eq!(report.total, 1);
        assert_eq!(report.checked, 1);
        assert!(report.missing.is_empty());
        let _ = fs::remove_dir_all(base);
    }
}
