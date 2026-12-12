"""WebSocket 端点：AI 分析和采集进度的实时推送。"""

import hmac

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
import logging

from app.config import settings
from app.utils.auth import is_loopback_host

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ws", tags=["websocket"])


class ConnectionManager:
    """管理 WebSocket 连接和广播消息。"""

    def __init__(self) -> None:
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket) -> None:
        """接受新的 WebSocket 连接。"""
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        """移除断开的连接（存在性保护：并发断开时忽略重复移除）。"""
        try:
            self.active_connections.remove(websocket)
        except ValueError as exc:
            logger.debug("disconnect: 忽略异常（预期降级）：%s", exc)
            pass

    async def broadcast(self, message: dict) -> None:
        """向所有已连接的客户端广播消息。"""
        disconnected = []
        for connection in self.active_connections:
            try:
                await connection.send_json(message)
            except Exception:
                disconnected.append(connection)
        for conn in disconnected:
            if conn in self.active_connections:
                self.active_connections.remove(conn)

    async def send_to(self, websocket: WebSocket, message: dict) -> None:
        """向单个客户端发送消息。"""
        try:
            await websocket.send_json(message)
        except Exception:
            self.disconnect(websocket)


# 全局连接管理器实例
manager = ConnectionManager()


def _websocket_allowed(websocket: WebSocket) -> bool:
    """WebSocket 与 HTTP 同口径鉴权。

    浏览器 WebSocket API 不能自定义请求头，因此 API Key 允许走 ``api_key`` query；
    未配置 API Key 时只允许回环来源，和 HTTP 中间件保持一致。
    """
    if settings.api_key:
        provided = websocket.query_params.get("api_key") or websocket.headers.get(
            "x-api-key"
        )
        return bool(provided) and hmac.compare_digest(provided, settings.api_key)
    client_host = websocket.client.host if websocket.client else None
    return is_loopback_host(client_host)


@router.websocket("")
async def websocket_endpoint(websocket: WebSocket) -> None:
    """WebSocket 连接端点：实时推送分析进度和采集状态。

    客户端可发送 "ping" 来保持连接活跃。
    """
    if not _websocket_allowed(websocket):
        await websocket.close(code=1008, reason="缺少或无效的 API 密钥")
        return
    await manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception:
        manager.disconnect(websocket)
