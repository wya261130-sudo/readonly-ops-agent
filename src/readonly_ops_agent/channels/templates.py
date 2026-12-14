"""飞书（Feishu/Lark）与钉钉（DingTalk）通道适配模板。

开发者只需继承 `BaseChannel` 并实现 `start()` + 对应 `ChannelResponder`，
通过 `channel_registry.register(...)` 注册即可无缝接入核心只读排查引擎，无需修改任何核心代码。
"""

from __future__ import annotations

from readonly_ops_agent.channels.base import BaseChannel, MessageCallback


class FeishuChannelTemplate(BaseChannel):
    """飞书长连接机器人（lark-oapi ws.Client）适配模板。"""

    name = "feishu"
    description = "飞书（Feishu/Lark）事件长连接适配模板（需安装 lark-oapi 并填入 AppID/AppSecret）"

    def __init__(self, app_id: str = "", app_secret: str = "") -> None:
        self.app_id = app_id
        self.app_secret = app_secret

    async def start(self, on_message: MessageCallback) -> None:
        raise NotImplementedError(
            "FeishuChannelTemplate 为扩展骨架：请安装 `lark-oapi`，在 `im.message.receive_v1` 回调中构造 "
            "`ChannelMessage` 并调用 `await on_message(msg, responder)`。"
        )


class DingTalkChannelTemplate(BaseChannel):
    """钉钉 Stream 模式机器人（dingtalk-stream）适配模板。"""

    name = "dingtalk"
    description = "钉钉（DingTalk）Stream 模式适配模板（需安装 dingtalk-stream 并填入 ClientID/ClientSecret）"

    def __init__(self, client_id: str = "", client_secret: str = "") -> None:
        self.client_id = client_id
        self.client_secret = client_secret

    async def start(self, on_message: MessageCallback) -> None:
        raise NotImplementedError(
            "DingTalkChannelTemplate 为扩展骨架：请安装 `dingtalk-stream`，在 ChatbotHandler.process 中构造 "
            "`ChannelMessage` 并调用 `await on_message(msg, responder)`。"
        )
