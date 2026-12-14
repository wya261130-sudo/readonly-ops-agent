"""端到端验证：上层接入通道（Channel）与底层模型引擎（Engine）双层可插拔架构。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from readonly_ops_agent.channels import (
    BaseChannel,
    ChannelMessage,
    ChannelRegistry,
    ChannelResponder,
    MessageCallback,
    build_default_channel_registry,
)
from readonly_ops_agent.config import AppConfig
from readonly_ops_agent.core.orchestrator import OpsAgentOrchestrator
from readonly_ops_agent.core.session_manager import IssueRequest
from readonly_ops_agent.engines import BaseTroubleshootEngine, EngineRegistry


class _MemoryResponder(ChannelResponder):
    def __init__(self) -> None:
        self.progress: list[str] = []
        self.finals: list[str] = []
        self.files: list[Path] = []

    async def send_progress(self, text: str) -> None:
        self.progress.append(text)

    async def send_final(self, text: str) -> None:
        self.finals.append(text)

    async def send_file(self, file_path: Path, caption: str = "") -> bool:
        self.files.append(file_path)
        return True


class _CustomSlackLikeChannel(BaseChannel):
    """演示：只需 15 行代码即可接入任意第三方 IM / Web / 告警平台。"""

    name = "custom_im"
    description = "自定义第三方 IM 通道示例"

    async def start(self, on_message: MessageCallback) -> None:
        return None


class _CustomMockEngine(BaseTroubleshootEngine):
    """演示：只需实现 troubleshoot() 即可接入任意自定义大模型/本地模型/Agent 框架。"""

    name = "custom_llm"
    description = "自定义私有大模型引擎示例"

    async def troubleshoot(self, req: IssueRequest, model: str, on_progress=None, **kwargs) -> str:
        if on_progress:
            await on_progress("正在使用自定义大模型分析只读证据...")
        return (
            "## 结论与根因摘要\n"
            f"- **归档标题**：自定义引擎定位-{req.problem[:12]}\n"
            f"- **结论**：已通过自定义引擎 `{model}` 完成只读分析（目标 `{req.endpoint}`）。\n"
            "- **核心根因**：示例只读日志中发现连接池耗尽。\n"
            "- **处理建议**：核查上游连接超时配置。\n"
        )


def test_pluggable_channel_and_engine_end_to_end(tmp_path: Path, monkeypatch) -> None:
    """验证自定义 Channel + 自定义 Engine 热插拔注册、运行与离线文档回传。"""
    import readonly_ops_agent.core.orchestrator as orch_mod

    monkeypatch.setattr(orch_mod, "run_preflight_triage", lambda **kwargs: "[Mock Preflight] CPU 12%, Disk 30%")
    cfg = AppConfig.from_env(None)
    cfg = AppConfig(**{**cfg.__dict__, "history_kb_dir": tmp_path / "kb", "agent_backend": "dry_run"})

    # 1. 上层通道注册表可动态接入自定义通道
    channels: ChannelRegistry = build_default_channel_registry(cfg, tmp_path)
    assert {"cli", "wecom", "webhook", "feishu", "dingtalk"}.issubset(set(channels.list_names()))
    channels.register(_CustomSlackLikeChannel())
    assert channels.get("custom_im").name == "custom_im"

    # 2. 底层引擎注册表可动态接入并热切换自定义模型引擎
    engines = EngineRegistry(cfg, tmp_path, state_file=tmp_path / "runtime_state.json")
    engines.register(_CustomMockEngine())
    assert "custom_llm" in engines.list_backends()

    orchestrator = OpsAgentOrchestrator(config=cfg, project_root=tmp_path, engine_registry=engines)

    async def _scenario() -> None:
        # 2a. 在任意通道中通过 /use 热切换到底层自定义引擎
        r_switch = _MemoryResponder()
        await orchestrator.handle_message(
            ChannelMessage(channel="custom_im", conversation_key="custom:room1", sender_id="u1", text="/use custom_llm"),
            r_switch,
        )
        assert engines.active_backend == "custom_llm"
        assert r_switch.finals and "custom_llm" in r_switch.finals[-1]

        # 2b. 发送排查请求（endpoint 留空避免真实 SSH，验证完整编排与精简卡片输出）
        r_run = _MemoryResponder()
        await orchestrator.handle_message(
            ChannelMessage(
                channel="custom_im",
                conversation_key="custom:room1",
                sender_id="u1",
                text="环境信息：10.0.0.10:22\n问题：告警推送延迟\n需求：排查定位问题",
            ),
            r_run,
        )
        # 因为 10.0.0.10 不可达，preflight 会在超时/拒绝后优雅降级，引擎依然产出完整报告
        assert r_run.finals
        assert "连接池耗尽" in r_run.finals[-1]

        # 2c. 通过同一抽象协议按需下载离线 Word 报告
        r_doc = _MemoryResponder()
        await orchestrator.handle_message(
            ChannelMessage(channel="custom_im", conversation_key="custom:room1", sender_id="u1", text="下载文档"),
            r_doc,
        )
        assert len(r_doc.files) == 1 and r_doc.files[0].suffix == ".docx" and r_doc.files[0].exists()

    asyncio.run(_scenario())
