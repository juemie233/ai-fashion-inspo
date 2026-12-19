"""以脱离当前终端的方式启动后台进程。

供 ``restart.bat`` / ``restart.sh`` / ``ensure-services.sh`` 启动 supervisor 与
face-service 使用。普通 ``start /B`` 或 ``nohup ... &`` 在这些 Windows 终端
窗口关闭时仍可能收到控制台关闭事件并连带退出，导致「一键重启后运行一段
时间服务消失」。本脚本在 Windows 使用 ``DETACHED_PROCESS`` +
``CREATE_NEW_PROCESS_GROUP``，在 POSIX 使用新会话，让子进程脱离调用方终端。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def build_arg_parser() -> argparse.ArgumentParser:
    """构造参数解析器。"""
    parser = argparse.ArgumentParser(description="后台启动进程并重定向日志")
    parser.add_argument("--log", required=True, help="标准输出/错误日志文件路径")
    parser.add_argument("--cwd", default=None, help="子进程工作目录（可选）")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="启动命令")
    return parser


def _resolve_executable(command: list[str], cwd: str | None) -> list[str]:
    """当命令使用相对路径且指定了 cwd 时，先把可执行文件解析为绝对路径。"""
    if not cwd or not command:
        return command
    executable = Path(command[0])
    if executable.is_absolute():
        return command
    candidate = Path(cwd) / executable
    candidates = [candidate]
    if sys.platform.startswith("win") and candidate.suffix == "":
        candidates.append(candidate.with_suffix(".exe"))
    for item in candidates:
        if item.is_file():
            return [str(item.resolve()), *command[1:]]
    return command


def main() -> int:
    """解析参数并启动后台进程，返回 0 表示启动请求已发出。"""
    args = build_arg_parser().parse_args()
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        print("缺少要启动的命令", file=sys.stderr)
        return 2

    log_path = Path(args.log)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cwd = str(Path(args.cwd)) if args.cwd else None
    command = _resolve_executable(command, cwd)

    popen_kwargs: dict = {
        "cwd": cwd,
        "stdin": subprocess.DEVNULL,
        "stdout": None,
        "stderr": subprocess.STDOUT,
        "close_fds": True,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        popen_kwargs["start_new_session"] = True

    with log_path.open("ab") as log:
        popen_kwargs["stdout"] = log
        proc = subprocess.Popen(command, **popen_kwargs)
    print(proc.pid)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
