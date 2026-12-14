"""上层通道层抽象接口：支持企业微信、飞书、钉钉、Slack、Webhook、CLI 等任意入口热插拔。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class ChannelMessage:
    """通道无关的统一入站消息结构。"""

    channel: str
    conversation_key: str
    sender_id: str
    text: str
    chat_type: str = "single"
    chat_id: str = ""
    image_paths: list[str] = field(default_factory=list)
    quoted_text: str = ""
    raw: Any = None


class ChannelResponder(ABC):
    """通道无关的统一出站响应器。"""

    @abstractmethod
    async def send_progress(self, text: str) -> None:
        """发送或刷新排查过程中的流式进度消息。"""

    @abstractmethod
    async def send_final(self, text: str) -> None:
        """发送最终排查结论或指令回复。"""

    async def send_file(self, file_path: Path, caption: str = "") -> bool:
        """可选能力：发送离线报告文件（.docx / .md）。不支持文件传输的通道可返回 False。"""
        return False


MessageCallback = Callable[[ChannelMessage, ChannelResponder], Awaitable[None]]


class BaseChannel(ABC):
    """所有上层接入通道（WeCom / Feishu / DingTalk / Webhook / CLI / 自定义）的统一抽象基类。"""

    name: str = "base"
    description: str = ""

    @abstractmethod
    async def start(self, on_message: MessageCallback) -> None:
        """启动通道监听循环，收到消息后构造 ChannelMessage + ChannelResponder 并回调 on_message。"""

    async def stop(self) -> None:
        """优雅停止通道连接（可选重写）。"""


class ChannelRegistry:
    """可插拔通道注册表：支持内置通道与用户自定义通道动态注册。"""

    def __init__(self) -> None:
        self._channels: dict[str, BaseChannel] = {}

    def register(self, channel: BaseChannel) -> None:
        self._channels[channel.name.lower()] = channel

    def get(self, name: str) -> BaseChannel:
        key = name.strip().lower()
        if key not in self._channels:
            available = ", ".join(sorted(self._channels.keys()))
            raise KeyError(f"未知通道 `{name}`，当前可用通道：{available}")
        return self._channels[key]

    def list_names(self) -> list[str]:
        return sorted(self._channels.keys())

    def describe_all(self) -> str:
        lines = []
        for key in sorted(self._channels.keys()):
            ch = self._channels[key]
            lines.append(f"- `{ch.name}`：{ch.description}")
        return "\n".join(lines)
