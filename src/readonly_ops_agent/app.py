"""readonly-ops-agent 统一启动入口。

支持通过 `--channel` 任意选择上层对接层（cli / wecom / webhook / feishu / dingtalk / 自定义）
以及通过 `--engine` 任意选择底层大模型引擎（openai_compat / dry_run / cli_agent / codex / local_ls / layered / 自定义）。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from readonly_ops_agent.channels import build_default_channel_registry
from readonly_ops_agent.config import AppConfig
from readonly_ops_agent.core.orchestrator import OpsAgentOrchestrator
from readonly_ops_agent.engines import EngineRegistry


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="readonly-ops-agent",
        description="可插拔通道 + 可插拔大模型引擎的代码级只读运维排查 Agent",
    )
    parser.add_argument("--channel", default="", help="上层接入通道：cli / wecom / webhook / feishu / dingtalk")
    parser.add_argument("--engine", default="", help="底层模型引擎：openai_compat / dry_run / cli_agent / codex / local_ls")
    parser.add_argument("--model", default="", help="覆盖默认模型名（如 deepseek-chat / qwen-max / gpt-4o）")
    parser.add_argument("--prompt", default="", help="CLI 通道单次执行模式的问题描述")
    parser.add_argument("--env-file", default=".env", help=".env 配置文件路径")
    parser.add_argument("--list-plugins", action="store_true", help="列出当前已注册的全部上层通道与底层引擎")
    return parser.parse_args()


async def run_app(args: argparse.Namespace) -> None:
    project_root = Path.cwd()
    env_path = Path(args.env_file) if args.env_file else None
    config = AppConfig.from_env(env_path if env_path and env_path.exists() else None)

    engines = EngineRegistry(config, project_root)
    if args.engine:
        engines.switch_backend(args.engine)
    if args.model:
        engines.switch_model(args.model)

    channels = build_default_channel_registry(config, project_root, cli_prompt=args.prompt)

    if args.list_plugins:
        print("=== 已注册上层通道 (Channels) ===")
        print(channels.describe_all())
        print("\n=== 已注册底层引擎 (Engines) ===")
        for name, desc in engines.list_backends().items():
            print(f"- `{name}`：{desc}")
        return

    channel_name = (args.channel or config.channel or "cli").strip().lower()
    channel = channels.get(channel_name)
    orchestrator = OpsAgentOrchestrator(config=config, project_root=project_root, engine_registry=engines)

    logging.info("启动 readonly-ops-agent: channel=%s engine=%s model=%s", channel.name, engines.active_backend, engines.active_model)
    try:
        await channel.start(orchestrator.handle_message)
    finally:
        await channel.stop()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = parse_args()
    asyncio.run(run_app(args))


if __name__ == "__main__":
    main()
