@echo off
chcp 936 >nul
setlocal EnableExtensions EnableDelayedExpansion
title Qwen4 35B A3B IQ3_XXS llama.cpp 服务

rem ── 图生图 Qwen4 视觉辅助服务一键启动 ──
rem 类似 ComfyUI 的 run_nvidia_gpu.bat：双击启动，关闭本窗口即停止。
rem 本机已验证组合：IQ3_XXS abliterated 主分片 + IQ4_NL PLE + mmproj-BF16。
rem 可用环境变量覆盖：QWEN4_RUNTIME_DIR / QWEN4_MODEL_DIR / QWEN4_PORT / QWEN4_CTX。

if not defined QWEN4_RUNTIME_DIR set "QWEN4_RUNTIME_DIR=D:\tools\llama-b13435-cuda-12.4"
if not defined QWEN4_MODEL_DIR set "QWEN4_MODEL_DIR=D:\models\qwen4-iq3xxs"
if not defined QWEN4_PORT set "QWEN4_PORT=8090"
if not defined QWEN4_CTX set "QWEN4_CTX=4096"

set "LLAMA_SERVER=%QWEN4_RUNTIME_DIR%\llama-server.exe"
set "MODEL_PATH=%QWEN4_MODEL_DIR%\Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-abliterated-00001-of-00002.gguf"
set "PLE_PATH=%QWEN4_MODEL_DIR%\engram\Qwen4-35B-A3B-engram-IQ4_NL.gguf"
set "MMPROJ_PATH=%QWEN4_MODEL_DIR%\mmproj-BF16.gguf"

if not exist "%LLAMA_SERVER%" (
  echo [错误] 未找到 llama-server.exe：
  echo        %LLAMA_SERVER%
  echo        请确认已安装 Qwen4 版 llama.cpp，或用 QWEN4_RUNTIME_DIR 指定目录。
  goto :fail
)
if not exist "%MODEL_PATH%" (
  echo [错误] 未找到 IQ3_XXS 主分片：
  echo        %MODEL_PATH%
  echo        请确认模型已下载，或用 QWEN4_MODEL_DIR 指定目录。
  goto :fail
)
if not exist "%PLE_PATH%" (
  echo [错误] 未找到 IQ4_NL PLE 表：
  echo        %PLE_PATH%
  echo        请把 PLE 放到 engram 目录，或用 QWEN4_MODEL_DIR 指定模型根目录。
  goto :fail
)
if not exist "%MMPROJ_PATH%" (
  echo [错误] 未找到视觉投影 mmproj-BF16.gguf：
  echo        %MMPROJ_PATH%
  echo        图片识别需要该文件；请确认模型目录完整。
  goto :fail
)

if /I "%~1"=="--check" (
  echo [OK] Qwen4 启动路径检查通过
  echo      服务地址：http://127.0.0.1:%QWEN4_PORT%
  echo      运行时：%QWEN4_RUNTIME_DIR%
  echo      模型目录：%QWEN4_MODEL_DIR%
  exit /b 0
)

where curl >nul 2>nul
if not errorlevel 1 (
  curl -fsS --max-time 2 "http://127.0.0.1:%QWEN4_PORT%/health" >nul 2>nul
  if not errorlevel 1 (
    echo [提示] Qwen4 服务已经在运行：http://127.0.0.1:%QWEN4_PORT%
    echo        如需重启，请先关闭原来的服务窗口。
    exit /b 0
  )
)

echo ============================================================
echo   Qwen4-35B-A3B IQ3_XXS 视觉辅助服务
echo   服务地址：http://127.0.0.1:%QWEN4_PORT%
echo   上下文：%QWEN4_CTX% tokens    （关闭思考模式）
echo   停止服务：关闭本窗口 或 Ctrl+C
echo ============================================================
echo.
echo 首次加载需要 20~60 秒；如遇显存不足，请先关闭其它占显存的程序。
echo.

"%LLAMA_SERVER%" ^
  -m "%MODEL_PATH%" ^
  --ple "%PLE_PATH%" ^
  --mmproj "%MMPROJ_PATH%" ^
  -ngl 99 ^
  -ot per_layer_token_embd=CPU ^
  --load-mode mmap ^
  --lazy-mode on ^
  --fit on ^
  -c %QWEN4_CTX% ^
  -ctk q8_0 ^
  -ctv q8_0 ^
  --image-min-tokens 512 ^
  --image-max-tokens 512 ^
  -rea off ^
  --host 127.0.0.1 ^
  --port %QWEN4_PORT%
set "SERVER_EXIT=!errorlevel!"

echo.
if not "!SERVER_EXIT!"=="0" (
  echo [错误] Qwen4 服务已退出，退出码 !SERVER_EXIT!
  echo        常见原因：显存或系统内存不足、端口 %QWEN4_PORT% 被占用、模型文件不完整。
  pause
)
exit /b !SERVER_EXIT!

:fail
echo.
pause
exit /b 1
