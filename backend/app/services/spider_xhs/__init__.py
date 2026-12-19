"""Spider_XHS 外部采集桥接服务（方案 A）。

- ``bridge``：外部仓库/独立环境探测、桥接命令构造与子进程执行；
- ``importer``：把桥接 manifest 中的笔记媒体导入本地素材库。
"""

from app.services.spider_xhs.bridge import (
    SpiderXhsBridgeError,
    SpiderXhsTimeoutError,
    build_bridge_command,
    cookie_file_path,
    load_manifest,
    reset_bridge_output_dir,
    resolve_spider_xhs_python,
    run_bridge,
    spider_xhs_status,
)

__all__ = [
    "SpiderXhsBridgeError",
    "SpiderXhsTimeoutError",
    "build_bridge_command",
    "cookie_file_path",
    "load_manifest",
    "reset_bridge_output_dir",
    "resolve_spider_xhs_python",
    "run_bridge",
    "spider_xhs_status",
]
