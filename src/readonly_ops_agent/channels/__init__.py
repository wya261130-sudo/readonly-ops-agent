"""上层通道注册工厂：内置 CLI / WeCom / Webhook / Feishu(模板) / DingTalk(模板)，支持外部动态注册。"""

from __future__ import annotations

from pathlib import Path

from readonly_ops_agent.channels.base import (
    BaseChannel,
    ChannelMessage,
    ChannelRegistry,
    ChannelResponder,
    MessageCallback,
)
from readonly_ops_agent.channels.cli_channel import CLIChannel
from readonly_ops_agent.channels.templates import DingTalkChannelTemplate, FeishuChannelTemplate
from readonly_ops_agent.channels.webhook_channel import WebhookChannel
from readonly_ops_agent.channels.wecom_channel import WeComChannel
from readonly_ops_agent.config import AppConfig


def build_default_channel_registry(
    config: AppConfig,
    project_root: Path,
    cli_prompt: str = "",
) -> ChannelRegistry:
    """构建默认通道注册表，所有通道均实现统一的 BaseChannel 接口。"""
    registry = ChannelRegistry()
    registry.register(CLIChannel(initial_prompt=cli_prompt))
    registry.register(WeComChannel(config=config, media_dir=project_root / "logs" / "media"))
    registry.register(
        WebhookChannel(
            host=config.webhook_host,
            port=config.webhook_port,
            token=config.webhook_token,
        )
    )
    registry.register(FeishuChannelTemplate())
    registry.register(DingTalkChannelTemplate())
    return registry


__all__ = [
    "BaseChannel",
    "ChannelMessage",
    "ChannelResponder",
    "ChannelRegistry",
    "MessageCallback",
    "CLIChannel",
    "WeComChannel",
    "WebhookChannel",
    "FeishuChannelTemplate",
    "DingTalkChannelTemplate",
    "build_default_channel_registry",
]
