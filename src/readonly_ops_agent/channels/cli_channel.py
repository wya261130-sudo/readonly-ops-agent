"""零配置交互式终端通道（CLIChannel）：无需配置任何 IM 凭据即可体验完整只读排查流程。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from readonly_ops_agent.channels.base import BaseChannel, ChannelMessage, ChannelResponder, MessageCallback


class _CLIResponder(ChannelResponder):
    def __init__(self) -> None:
        self._last_progress = ""

    async def send_progress(self, text: str) -> None:
        last_line = text.strip().splitlines()[-1] if text.strip() else ""
        if last_line and last_line != self._last_progress:
            self._last_progress = last_line
            print(f"[进度] {last_line}")

    async def send_final(self, text: str) -> None:
        print("\n" + "=" * 60)
        print(text)
        print("=" * 60 + "\n")

    async def send_file(self, file_path: Path, caption: str = "") -> bool:
        print(f"[离线报告已生成] {file_path}" + (f" ({caption})" if caption else ""))
        return True


class CLIChannel(BaseChannel):
    name = "cli"
    description = "本地交互式终端通道（零配置开箱体验，支持单次或连续多轮追问）"

    def __init__(self, initial_prompt: str = "", conversation_key: str = "cli:local") -> None:
        self.initial_prompt = initial_prompt.strip()
        self.conversation_key = conversation_key
        self._stop_event = asyncio.Event()

    async def start(self, on_message: MessageCallback) -> None:
        if self.initial_prompt:
            msg = ChannelMessage(
                channel=self.name,
                conversation_key=self.conversation_key,
                sender_id="cli_user",
                text=self.initial_prompt,
            )
            await on_message(msg, _CLIResponder())
            return

        print("readonly-ops-agent 交互终端已就绪（输入 quit/exit 退出，支持空行结束多行输入）。")
        while not self._stop_event.is_set():
            try:
                line = await asyncio.to_thread(input, "\nops-agent> ")
            except (EOFError, KeyboardInterrupt):
                break
            text = line.strip()
            if not text:
                continue
            if text.lower() in {"quit", "exit", "/quit"}:
                break
            msg = ChannelMessage(
                channel=self.name,
                conversation_key=self.conversation_key,
                sender_id="cli_user",
                text=text,
            )
            await on_message(msg, _CLIResponder())

    async def stop(self) -> None:
        self._stop_event.set()
