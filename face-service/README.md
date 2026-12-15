# 人脸识别微服务（face-service）

独立 Python 3.10 环境运行的人脸识别子服务，供主后端（Python 3.12）通过 HTTP 调用。
解决 insightface 不支持 Python 3.12 的问题：主后端环境保持不变，人脸能力独立部署。

## 架构

```
主后端 (Python 3.12, FastAPI)  --HTTP-->  人脸识别子服务 (Python 3.10 + onnxruntime, 端口 18889)
```

主后端通过 `FaceRecognitionClient`（`FACE_SERVICE_URL` 环境变量，默认 `http://127.0.0.1:18889`）调用。

## 环境要求

- Python 3.10（insightface 官方支持 3.6~3.10；已安装于 `%LOCALAPPDATA%\Programs\Python\Python310`）
- NVIDIA GPU + CUDA 12.8 + cuDNN 9.x（已装于 `C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v12.8`；
  无 GPU 时自动回退 CPU）

## 快速开始

```bat
:: 1. 创建虚拟环境（仅首次）
"%LOCALAPPDATA%\Programs\Python\Python310\python.exe" -m venv .venv

:: 2. 安装依赖（仅首次，使用阿里云镜像；无需编译，全部有 wheel）
.venv\Scripts\pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/

:: 3. 放置模型（仅首次）
::    下载 buffalo_l 的 det_10g.onnx 与 w600k_r50.onnx 到 models/buffalo_l/
::    国内镜像（immich 重构版，动态输入）：
::      https://hf-mirror.com/immich-app/buffalo_l/resolve/main/detection/model.onnx
::      https://hf-mirror.com/immich-app/buffalo_l/resolve/main/recognition/model.onnx

:: 4. 启动服务（端口 18889）
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 18889
```

> 说明：本服务不依赖 insightface 包（其 Python 3.12 不兼容且源码编译需要
> MSVC Build Tools），而是用 onnxruntime 直接加载 buffalo_l 的 onnx 模型
> （RetinaFace 检测 + ArcFace 识别），推理后端与 insightface 原生一致。

> 安全：默认只监听 `127.0.0.1`，并由 `app/main.py` 拒绝非回环来源与跨站 Origin；
> 单张上传默认上限 20 MB、批量最多 64 张（`FACE_MAX_UPLOAD_BYTES` /
> `FACE_MAX_BATCH_FILES` 可调）。确需局域网/容器访问时显式设置
> `FACE_SERVICE_ALLOW_REMOTE=1` 并自行做网络隔离；人脸特征是生物特征数据，不建议暴露。

## API

| 方法 | 路径 | 说明 |
| ---- | ---- | ---- |
| GET | /health | 健康检查 + 模型加载状态 |
| POST | /api/face/embed | 上传图片，返回人脸检测框与 512 维特征 |
| POST | /api/face/embed-batch | 批量上传多张图片、逐张返回结果（素材库人脸扫描用；单张无脸或解码失败记 item 级错误，不拖垮整批） |
| POST | /api/face/register | 历史/独立调试接口；主后端不使用，正常流程不会写入此库 |
| POST | /api/face/match | 历史/独立调试接口；主后端使用自身矩阵匹配（`face_match.py`） |
| GET | /api/face/persons | 历史/独立调试接口；主后端人物特征存主库 `blogger_face_embeddings` / `model_face_embeddings` |
| DELETE | /api/face/persons/{id} | 历史/独立调试接口；主后端注销走 `/api/bloggers/{id}/face` |

> 主后端实际只调用 `/health`、`/api/face/embed`、`/api/face/embed-batch`；
> 注册/匹配/注销的数据真源在主后端数据库。上表后四个接口仅为兼容旧脚本保留，
> 与主库不同步，不要把它们当作生产数据。

## 性能

解码 + 检测 + 特征提取是 CPU+GPU 重活，**统一放在推理线程池里跑**，不占用事件循环——
否则单个 uvicorn 事件循环会被逐张推理堵死，主后端开再多并发也会被串行化。

- `FACE_EMBED_WORKERS`（环境变量，默认 8）：推理线程池上限。要与主后端
  `EMBED_CONCURRENCY` 对齐才能喂满；**不要**改成默认执行器的 32 线程（内存与 GPU 会互相抢占）。
- 实测（300 张真实素材 / RTX 5060 Ti）：串行 59.6 ms/张（16.8 张/秒）→ 4 线程 2.87× →
  **8 线程 3.6×**（60 张/秒）；1000 张持续 57 张/秒、无衰减。
- 只提高主后端并发**没有用**：改前实测「8 路并发 / 串行」只有 1.03×，必须两侧同时具备。

## 数据

- 注册数据存于本地 `face_service.db`（SQLite，特征向量 float32 BLOB），与主后端数据库隔离。
- 模型目录：`models/`（buffalo_l 检测 + 识别）。
