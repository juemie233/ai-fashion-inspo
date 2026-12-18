//! `hash-tree` / `verify-copy` CLI 黑盒契约测试。
//!
//! 覆盖：manifest 兼容的 `{相对路径: sha256}` 输出、`--dirs` 范围、
//! `--output` 文件与 stdout 输出、缺失/损坏/已变/多余分类、`--live-source`
//! 语义、`--exclude-dirs` 与错误退出契约。

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};

const BIN: &str = env!("CARGO_BIN_EXE_media-worker");
const SHA256_ABC: &str = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";
const SHA256_HELLO: &str = "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824";

struct TempDir(PathBuf);

impl TempDir {
    fn new(tag: &str) -> Self {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("media-worker-tree-{tag}-{stamp}"));
        fs::create_dir_all(&dir).unwrap();
        Self(dir)
    }

    fn path(&self) -> &Path {
        &self.0
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn write_file(root: &Path, rel: &str, bytes: &[u8]) {
    let path = root.join(rel);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, bytes).unwrap();
}

fn run(args: &[&str]) -> Output {
    Command::new(BIN)
        .args(args)
        .stdin(Stdio::null())
        .output()
        .expect("media-worker 应可启动")
}

fn parse_stdout(output: &Output) -> Value {
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(output.status.success(), "命令失败：{stderr}");
    assert!(stderr.is_empty(), "成功路径不应写 stderr：{stderr}");
    let text = String::from_utf8(output.stdout.clone()).unwrap();
    assert!(text.ends_with('\n'), "stdout 应以换行结尾：{text:?}");
    serde_json::from_str(text.trim_end()).expect("stdout 应为合法 JSON")
}

fn assert_failure(output: &Output, reason: &str) {
    assert_eq!(output.status.code(), Some(1));
    assert!(output.stdout.is_empty(), "失败路径 stdout 应为空");
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.contains("media-worker 失败"), "stderr={stderr}");
    assert!(
        stderr.contains(reason),
        "stderr 应包含「{reason}」：{stderr}"
    );
}

#[test]
fn hash_tree_outputs_manifest_compatible_hashes() {
    let dir = TempDir::new("hash-tree");
    let root = dir.path().join("storage");
    write_file(&root, "images/a.txt", b"abc");
    write_file(&root, "thumbnails/b.txt", b"hello");
    write_file(&root, "root.txt", b"abc");
    let report_path = dir.path().join("out/report.json");

    let output = run(&[
        "hash-tree",
        root.to_str().unwrap(),
        "--dirs",
        "images,missing",
        "--output",
        report_path.to_str().unwrap(),
    ]);
    assert!(output.status.success());
    assert!(output.stdout.is_empty());
    let report: Value = serde_json::from_slice(&fs::read(&report_path).unwrap()).unwrap();
    assert_eq!(report["dirs"], json!(["images", "missing"]));
    assert_eq!(report["files"], 1);
    assert_eq!(report["bytes"], 3);
    assert_eq!(report["hashes"], json!({ "images/a.txt": SHA256_ABC }));
    assert_eq!(report["errors"], json!([]));

    // 省略 --dirs 时扫描整个根目录（含根下文件与其它目录）
    let all = parse_stdout(&run(&["hash-tree", root.to_str().unwrap()]));
    assert_eq!(all["files"], 3);
    assert_eq!(all["hashes"]["images/a.txt"], SHA256_ABC);
    assert_eq!(all["hashes"]["thumbnails/b.txt"], SHA256_HELLO);
    assert_eq!(all["hashes"]["root.txt"], SHA256_ABC);
}

#[test]
fn hash_tree_rejects_missing_root_and_unsafe_dirs() {
    let dir = TempDir::new("hash-tree-err");
    assert_failure(
        &run(&["hash-tree", dir.path().join("nope").to_str().unwrap()]),
        "不存在",
    );
    assert_failure(
        &run(&[
            "hash-tree",
            dir.path().to_str().unwrap(),
            "--dirs",
            "../etc",
        ]),
        "非法目录",
    );
    assert_failure(
        &run(&["hash-tree", dir.path().to_str().unwrap(), "--dirs", ""]),
        "--dirs 不能为空",
    );
}

#[test]
fn verify_copy_reports_all_categories_with_live_source() {
    let dir = TempDir::new("verify-copy");
    let src = dir.path().join("src");
    let dest = dir.path().join("dest");
    write_file(&src, "images/good.bin", b"good");
    write_file(&dest, "images/good.bin", b"good");
    write_file(&src, "images/corrupt.bin", b"same");
    write_file(&dest, "images/corrupt.bin", b"SAME");
    write_file(&src, "images/changed.bin", b"new-size");
    write_file(&dest, "images/changed.bin", b"old");
    write_file(&src, "images/missing.bin", b"x");
    write_file(&dest, "images/extra.bin", b"y");

    let report = parse_stdout(&run(&[
        "verify-copy",
        src.to_str().unwrap(),
        dest.to_str().unwrap(),
        "--dirs",
        "images",
        "--live-source",
    ]));
    assert_eq!(report["live_source"], true);
    assert_eq!(report["ok"], false);
    assert_eq!(report["total"], 4);
    assert_eq!(report["dest_files"], 4);
    assert_eq!(report["checked"], 1);
    assert_eq!(report["corrupt"], json!(["images/corrupt.bin"]));
    assert_eq!(report["changed"], json!(["images/changed.bin"]));
    assert_eq!(report["missing"], json!([]));
    assert_eq!(report["source_only"], json!(["images/missing.bin"]));
    assert_eq!(report["extra"], json!(["images/extra.bin"]));
    assert_eq!(report["errors"], json!([]));
    assert_eq!(
        report["size_mismatches"],
        json!([{
            "path": "images/changed.bin",
            "src_size": 8,
            "dest_size": 3
        }])
    );
}

#[test]
fn verify_copy_without_live_source_fails_on_size_mismatch() {
    let dir = TempDir::new("verify-copy-strict");
    let src = dir.path().join("src");
    let dest = dir.path().join("dest");
    write_file(&src, "images/a.bin", b"new-size");
    write_file(&dest, "images/a.bin", b"old");
    write_file(&src, "images/same.bin", b"ok");
    write_file(&dest, "images/same.bin", b"ok");
    let report_path = dir.path().join("report.json");

    let output = run(&[
        "verify-copy",
        src.to_str().unwrap(),
        dest.to_str().unwrap(),
        "--dirs",
        "images",
        "--output",
        report_path.to_str().unwrap(),
    ]);
    assert!(output.status.success());
    let report: Value = serde_json::from_slice(&fs::read(&report_path).unwrap()).unwrap();
    assert_eq!(report["ok"], false);
    assert_eq!(report["changed"], json!([]));
    assert_eq!(report["checked"], 1);
    assert_eq!(report["size_mismatches"].as_array().unwrap().len(), 1);

    // 两边完全一致时 ok=true
    write_file(&dest, "images/a.bin", b"new-size");
    let ok_report = parse_stdout(&run(&[
        "verify-copy",
        src.to_str().unwrap(),
        dest.to_str().unwrap(),
        "--dirs",
        "images",
    ]));
    assert_eq!(ok_report["ok"], true);
    assert_eq!(ok_report["checked"], 2);
}

#[test]
fn verify_copy_without_live_source_reports_source_only_as_missing() {
    let dir = TempDir::new("verify-copy-strict-missing");
    let src = dir.path().join("src");
    let dest = dir.path().join("dest");
    write_file(&src, "images/good.bin", b"good");
    write_file(&dest, "images/good.bin", b"good");
    write_file(&src, "images/new.bin", b"new");
    let report = parse_stdout(&run(&[
        "verify-copy",
        src.to_str().unwrap(),
        dest.to_str().unwrap(),
        "--dirs",
        "images",
    ]));
    assert_eq!(report["ok"], false);
    assert_eq!(report["missing"], json!(["images/new.bin"]));
    assert_eq!(report["source_only"], json!([]));
}

#[test]
fn verify_copy_excludes_live_dirs_and_supports_prefix_wildcard() {
    let dir = TempDir::new("verify-copy-exclude");
    let src = dir.path().join("src");
    let dest = dir.path().join("dest");
    write_file(&src, "images/a.bin", b"same");
    write_file(&dest, "images/a.bin", b"same");
    write_file(&src, "logs/a.log", b"live");
    write_file(&src, "lancedb/a.lance", b"live");
    write_file(&src, "lancedb_backup_2026/a.bin", b"live");
    write_file(&src, "nested/images/logs/a.log", b"nested");

    let report = parse_stdout(&run(&[
        "verify-copy",
        src.to_str().unwrap(),
        dest.to_str().unwrap(),
        "--exclude-dirs",
        "logs,lancedb,lancedb_backup_*",
        "--live-source",
    ]));
    assert_eq!(report["ok"], true);
    assert_eq!(report["total"], 1);
    assert_eq!(report["checked"], 1);
    assert_eq!(
        report["excluded_dirs"],
        json!(["logs", "lancedb", "lancedb_backup_*"])
    );
    assert_failure(
        &run(&[
            "verify-copy",
            src.to_str().unwrap(),
            dest.to_str().unwrap(),
            "--exclude-dirs",
            "a/b",
        ]),
        "非法排除目录",
    );
}

#[test]
fn verify_copy_rejects_missing_dest() {
    let dir = TempDir::new("verify-copy-missing");
    let src = dir.path().join("src");
    write_file(&src, "images/a.bin", b"x");
    assert_failure(
        &run(&[
            "verify-copy",
            src.to_str().unwrap(),
            dir.path().join("dest").to_str().unwrap(),
        ]),
        "目标端目录不存在",
    );
}
