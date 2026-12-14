"""通用 HTTP Webhook 通道（WebhookChannel）：方便对接自建运维平台、工单系统、Grafana/Alertmanager。"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from readonly_ops_agent.channels.base import BaseChannel, ChannelMessage, ChannelResponder, MessageCallback

logger = logging.getLogger(__name__)


class _WebhookResponder(ChannelResponder):
    """收集单次 HTTP 请求的最终响应与离线附件路径。"""

    def __init__(self) -> None:
        self.progress_logs: list[str] = []
        self.final_text: str = ""
        self.files: list[str] = []

    async def send_progress(self, text: str) -> None:
        self.progress_logs.append(text)

    async def send_final(self, text: str) -> None:
        self.final_text = text

    async def send_file(self, file_path: Path, caption: str = "") -> bool:
        self.files.append(str(file_path))
        return True


class WebhookChannel(BaseChannel):
    """基于 asyncio 的轻量 HTTP JSON 接入通道（无需额外 Web 框架依赖）。

    接口约定：
      POST /v1/message
      Header: X-Ops-Token: <WEBHOOK_TOKEN>（若配置）
      Body:   {"conversation_key": "web:ticket-1001", "sender_id": "ops", "text": "...", "image_paths": []}
      Return: {"ok": true, "reply": "...", "files": [...]}
    """

    name = "webhook"
    description = "通用 HTTP JSON Webhook 通道（对接自建运维平台、工单系统或告警回调）"

    def __init__(self, host: str = "127.0.0.1", port: int = 8080, token: str = "") -> None:
        self.host = host
        self.port = port
        self.token = token.strip()
        self._server: asyncio.AbstractServer | None = None

    async def start(self, on_message: MessageCallback) -> None:
        async def _handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                raw_header = await reader.readuntil(b"\r\n\r\n")
            except Exception:
                writer.close()
                return

            header_text = raw_header.decode("utf-8", errors="replace")
            lines = header_text.split("\r\n")
            request_line = lines[0] if lines else ""
            parts = request_line.split(" ")
            method = parts[0].upper() if len(parts) >= 2 else ""
            path = parts[1] if len(parts) >= 2 else ""

            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            content_len = int(headers.get("content-length", "0") or "0")
            body_bytes = await reader.readexactly(content_len) if content_len > 0 else b""

            if method == "GET" and path == "/healthz":
                await self._write_json(writer, 200, {"ok": True, "channel": self.name})
                return

            if method != "POST" or path != "/v1/message":
                await self._write_json(writer, 404, {"ok": False, "error": "not found"})
                return

            if self.token and headers.get("x-ops-token", "") != self.token:
                await self._write_json(writer, 401, {"ok": False, "error": "unauthorized"})
                return

            try:
                payload = json.loads(body_bytes.decode("utf-8"))
            except Exception as exc:
                await self._write_json(writer, 400, {"ok": False, "error": f"invalid json: {exc}"})
                return

            msg = ChannelMessage(
                channel=self.name,
                conversation_key=str(payload.get("conversation_key") or "webhook:default"),
                sender_id=str(payload.get("sender_id") or "webhook_user"),
                text=str(payload.get("text") or ""),
                image_paths=[str(p) for p in (payload.get("image_paths") or [])],
                raw=payload,
            )
            responder = _WebhookResponder()
            await on_message(msg, responder)
            await self._write_json(
                writer,
                200,
                {
                    "ok": True,
                    "reply": responder.final_text,
                    "files": responder.files,
                },
            )

        self._server = await asyncio.start_server(_handle_client, self.host, self.port)
        logger.info("WebhookChannel 已启动：http://%s:%d/v1/message", self.host, self.port)
        async with self._server:
            await self._server.serve_forever()

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    @staticmethod
    async def _write_json(writer: asyncio.StreamWriter, status: int, data: dict) -> None:
        reason = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 404: "Not Found"}.get(status, "OK")
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        resp = (
            f"HTTP/1.1 {status} {reason}\r\n"
            f"Content-Type: application/json; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("utf-8") + body
        writer.write(resp)
        await writer.drain()
        writer.close()
