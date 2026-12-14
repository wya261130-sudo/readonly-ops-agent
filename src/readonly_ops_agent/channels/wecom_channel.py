"""企业微信智能机器人通道适配器（WeComChannel）：实现 BaseChannel 协议。"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from readonly_ops_agent.channels.base import BaseChannel, ChannelMessage, ChannelResponder, MessageCallback
from readonly_ops_agent.channels.wecom_client import IncomingWeComMessage, WeComAIBotClient
from readonly_ops_agent.config import AppConfig

logger = logging.getLogger(__name__)


class _WeComResponder(ChannelResponder):
    """封装企业微信流式气泡刷新（含 540s 封顶自动转主动推送）与离线文件分片发送。"""

    def __init__(self, client: WeComAIBotClient, raw_msg: IncomingWeComMessage) -> None:
        self._client = client
        self._raw_msg = raw_msg
        self._stream_id = f"stream_{raw_msg.msgid or int(time.time() * 1000)}"
        self._started_at = time.monotonic()
        self._last_sent_at = 0.0
        self._stream_sealed = False

    def _target_chat_id(self) -> str:
        return self._raw_msg.target_chatid

    async def send_progress(self, text: str) -> None:
        if self._stream_sealed:
            return
        now = time.monotonic()
        # 接近企业微信单气泡 10 分钟限制前优雅封顶，后续最终结论改走主动推送
        if now - self._started_at >= 540:
            self._stream_sealed = True
            await self._client.reply_stream(
                req_id=self._raw_msg.req_id,
                stream_id=self._stream_id,
                content=text + "\n\n---\n⏳ 排查较深入，已接近单气泡刷新上限；完成后将自动发送新消息推送最终报告。",
                finish=True,
            )
            return
        if now - self._last_sent_at < 1.5:
            return
        self._last_sent_at = now
        await self._client.reply_stream(
            req_id=self._raw_msg.req_id,
            stream_id=self._stream_id,
            content=text,
            finish=False,
        )

    async def send_final(self, text: str) -> None:
        if self._stream_sealed:
            await self._client.send_proactive_markdown(self._target_chat_id(), text)
            return
        self._stream_sealed = True
        await self._client.reply_stream(
            req_id=self._raw_msg.req_id,
            stream_id=self._stream_id,
            content=text,
            finish=True,
        )

    async def send_file(self, file_path: Path, caption: str = "") -> bool:
        try:
            await self._client.send_proactive_file(self._target_chat_id(), file_path)
            if caption:
                await self._client.send_proactive_markdown(self._target_chat_id(), caption)
            return True
        except Exception as exc:
            logger.warning("企业微信发送离线文件失败: %s", exc)
            return False


class WeComChannel(BaseChannel):
    """企业微信智能机器人 API 长连接（WebSocket）通道插件。"""

    name = "wecom"
    description = "企业微信智能机器人长连接通道（免公网 IP，支持流式气泡、AES 截图解密与离线 Word 发送）"

    def __init__(self, config: AppConfig, media_dir: Path) -> None:
        self.config = config
        self.media_dir = media_dir
        self._client: WeComAIBotClient | None = None

    async def start(self, on_message: MessageCallback) -> None:
        if not self.config.wecom_bot_id or not self.config.wecom_bot_secret:
            raise RuntimeError("启用 `wecom` 通道前请在 .env 中配置 WECOM_BOT_ID 和 WECOM_BOT_SECRET。")

        self._client = WeComAIBotClient(
            bot_id=self.config.wecom_bot_id,
            bot_secret=self.config.wecom_bot_secret,
            ws_url=self.config.wecom_ws_url,
            heartbeat_interval=self.config.wecom_heartbeat_interval,
        )
        self.media_dir.mkdir(parents=True, exist_ok=True)

        async def _on_wecom_msg(raw_msg: IncomingWeComMessage) -> None:
            local_images: list[str] = []
            for idx, img in enumerate(raw_msg.images):
                try:
                    saved = await self._client.download_and_decrypt_image(
                        img,
                        self.media_dir,
                        prefix=f"{raw_msg.msgid or int(time.time())}_{idx}",
                    )
                    if saved is not None:
                        local_images.append(str(saved))
                except Exception as exc:
                    logger.warning("企微截图下载/解密失败: %s", exc)

            msg = ChannelMessage(
                channel=self.name,
                conversation_key=raw_msg.session_key,
                sender_id=raw_msg.userid,
                chat_type=raw_msg.chattype,
                chat_id=raw_msg.chatid,
                text=raw_msg.text,
                image_paths=local_images,
                quoted_text=raw_msg.quoted_text,
                raw=raw_msg,
            )
            responder = _WeComResponder(self._client, raw_msg)
            await on_message(msg, responder)

        await self._client.run_forever(_on_wecom_msg)

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.stop()
