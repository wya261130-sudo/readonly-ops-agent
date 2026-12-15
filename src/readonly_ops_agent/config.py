"""应用配置加载模块（支持可插拔上层通道与底层模型引擎）。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class AppConfig:
    """运行配置，全部从环境变量 / .env 加载。"""

    # 企业微信通道配置（仅 channel=wecom 时需要）
    wecom_bot_id: str
    wecom_bot_secret: str
    wecom_ws_url: str
    wecom_heartbeat_interval: int

    # 只读 SSH 安全网关与并发控制
    default_ssh_user: str
    default_ssh_password: str
    default_ssh_port: int
    ssh_connect_timeout: int
    ssh_command_timeout: int
    max_ssh_calls_per_turn: int
    max_concurrent_tasks: int

    history_kb_dir: Path

    # 底层推理引擎（openai_compat / dry_run / cli_agent / codex / local_ls / layered / 自定义注册名）
    agent_backend: str
    agent_model: str
    antigravity_ls_address: str
    antigravity_csrf_token: str
    antigravity_project_id: str

    # OpenAI 兼容 API（DeepSeek / Qwen / OpenAI / Ollama / vLLM 等）
    openai_base_url: str
    openai_api_key: str
    openai_model: str
    openai_max_steps: int

    # 外部 CLI Agent（Claude Code / Gemini CLI 等）
    cli_agent_cmd: str
    cli_agent_timeout: int

    # Codex CLI 配置
    codex_bin: str
    codex_model: str
    codex_sandbox: str
    codex_timeout: int
    codex_max_auto_resumes: int

    # 上层接入通道与通用 Webhook 配置（带默认值，保持构造兼容性）
    channel: str = "cli"
    webhook_host: str = "127.0.0.1"
    webhook_port: int = 8080
    webhook_token: str = ""

    # 知识库模式：local（本地自定义目录，默认）/ weknora（在线 WeKnora）/ hybrid（双库联合）
    kb_mode: str = "local"
    weknora_kb_url: str = ""
    weknora_api_key: str = ""
    weknora_email: str = ""
    weknora_password: str = ""
    weknora_tag_name: str = ""

    def effective_max_ssh_calls(self, deploy_mode: str = "single") -> int:
        """按部署形态自动分级计算单轮只读 SSH 步数预算（单机 1x、双机 1.5x、多机/容器集群 2x）。"""
        base = self.max_ssh_calls_per_turn
        if base <= 0:
            return 0
        mode = (deploy_mode or "single").strip().lower()
        if mode in {"multi", "cluster"}:
            return int(round(base * 2.0))
        if mode == "dual":
            return int(round(base * 1.5))
        return base

    @classmethod
    def from_env(cls, env_file: str | Path | None = None, override: bool = False) -> "AppConfig":
        if env_file is not None:
            load_dotenv(env_file, override=override)
        else:
            load_dotenv(override=override)

        engine_name = (
            os.getenv("OPS_ENGINE", "").strip()
            or os.getenv("AGENT_BACKEND", "").strip()
            or "openai_compat"
        ).lower()
        model_name = (
            os.getenv("OPS_MODEL", "").strip()
            or os.getenv("AGENT_MODEL", "").strip()
            or os.getenv("OPENAI_MODEL", "").strip()
            or "deepseek-chat"
        )

        return cls(
            channel=(os.getenv("OPS_CHANNEL", "cli").strip() or "cli").lower(),
            wecom_bot_id=os.getenv("WECOM_BOT_ID", "").strip(),
            wecom_bot_secret=os.getenv("WECOM_BOT_SECRET", "").strip(),
            wecom_ws_url=os.getenv("WECOM_WS_URL", "wss://openws.work.weixin.qq.com").strip(),
            wecom_heartbeat_interval=int(os.getenv("WECOM_HEARTBEAT_INTERVAL", "30")),
            webhook_host=os.getenv("WEBHOOK_HOST", "127.0.0.1").strip(),
            webhook_port=int(os.getenv("WEBHOOK_PORT", "8080")),
            webhook_token=os.getenv("WEBHOOK_TOKEN", "").strip(),
            default_ssh_user=os.getenv("DEFAULT_SSH_USER", "root").strip(),
            default_ssh_password=os.getenv("DEFAULT_SSH_PASSWORD", ""),
            default_ssh_port=int(os.getenv("DEFAULT_SSH_PORT", "22")),
            ssh_connect_timeout=int(os.getenv("SSH_CONNECT_TIMEOUT", "10")),
            ssh_command_timeout=int(os.getenv("SSH_COMMAND_TIMEOUT", "60")),
            max_ssh_calls_per_turn=int(os.getenv("MAX_SSH_CALLS_PER_TURN", "50")),
            max_concurrent_tasks=max(1, int(os.getenv("MAX_CONCURRENT_TASKS", "10"))),
            history_kb_dir=Path(os.getenv("HISTORY_KB_DIR", "").strip() or "./kb_records"),
            agent_backend=engine_name,
            agent_model=model_name,
            antigravity_ls_address=os.getenv("ANTIGRAVITY_LS_ADDRESS", "").strip(),
            antigravity_csrf_token=os.getenv("ANTIGRAVITY_CSRF_TOKEN", "").strip(),
            antigravity_project_id=os.getenv("TARGET_PROJECT_ID", "").strip(),
            openai_base_url=os.getenv("OPENAI_BASE_URL", "").strip(),
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            openai_model=os.getenv("OPENAI_MODEL", "deepseek-chat").strip(),
            openai_max_steps=int(os.getenv("OPENAI_MAX_STEPS", "12")),
            cli_agent_cmd=os.getenv("CLI_AGENT_CMD", "").strip(),
            cli_agent_timeout=int(os.getenv("CLI_AGENT_TIMEOUT", "300")),
            codex_bin=os.getenv("CODEX_BIN", "").strip(),
            codex_model=os.getenv("CODEX_MODEL", "").strip(),
            codex_sandbox=os.getenv("CODEX_SANDBOX", "danger-full-access").strip(),
            codex_timeout=int(os.getenv("CODEX_TIMEOUT", "600")),
            codex_max_auto_resumes=int(os.getenv("CODEX_MAX_AUTO_RESUMES", "3")),
            kb_mode=os.getenv("KB_MODE", "local").strip().lower() or "local",
            weknora_kb_url=os.getenv("WEKNORA_KB_URL", "").strip(),
            weknora_api_key=os.getenv("WEKNORA_API_KEY", "").strip(),
            weknora_email=os.getenv("WEKNORA_EMAIL", "").strip(),
            weknora_password=os.getenv("WEKNORA_PASSWORD", ""),
            weknora_tag_name=os.getenv("WEKNORA_TAG_NAME", "").strip(),
        )
