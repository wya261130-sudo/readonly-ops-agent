"""核心只读运维排查编排器（OpsAgentOrchestrator）。

严格遵循六边形架构：
- 对上只依赖统一的 ChannelMessage / ChannelResponder 抽象，不感知企业微信/飞书/钉钉/Webhook/CLI；
- 对下只依赖统一的 EngineRegistry / BaseTroubleshootEngine 抽象，不绑定任何特定大模型或客户端。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from pathlib import Path

from readonly_ops_agent.channels.base import ChannelMessage, ChannelResponder
from readonly_ops_agent.config import AppConfig
from readonly_ops_agent.core.kb_manager import HistoryKBManager
from readonly_ops_agent.core.metrics import format_metrics_summary, record_run_metric
from readonly_ops_agent.core.module_catalog import ModuleCatalog
from readonly_ops_agent.core.preflight import run_preflight_triage
from readonly_ops_agent.core.report_formatter import (
    export_markdown_to_docx,
    extract_archive_title,
    format_wecom_brief_reply,
    save_detail_report,
)
from readonly_ops_agent.core.session_manager import IssueRequest, SessionManager
from readonly_ops_agent.core.sop_manager import SOPManager
from readonly_ops_agent.core.weknora_kb import create_kb_manager
from readonly_ops_agent.engines import EngineRegistry

logger = logging.getLogger(__name__)

HELP_CMD_RE = re.compile(
    r"^(?:/help|/commands|/menu|帮助|指令|命令|菜单|用法|指令列表|所有指令|帮助文档)[?？!！。.\s]*$",
    re.IGNORECASE,
)


def build_help_markdown() -> str:
    """生成常用场景与全部指令速查手册。"""
    return (
        "### 📖 只读运维排查 Agent — 常用场景与指令手册\n\n"
        "#### 🎯 常用场景速查\n"
        "1. **发起排查**：发送包含 `环境信息`、`问题描述`、`需求` 的消息（可附 `涉及模块`、`设备/测点`、`部署形态：双机/容器集群` 及报错截图）。\n"
        "2. **带图排查**：群聊右键「引用」截图再 `@机器人` 或同框图文一起发送；私聊直接先发图再发字自动关联。\n"
        "3. **多轮追问（24h 有效）**：直接发文字自动沿用同一环境与上下文；跨窗口续问（群聊转私聊）发 `/resume` 选择会话编号或会话 ID。\n"
        "4. **运行中干预**：`/hint <线索>`（不中断排队接力）｜ `/steer <方向>`（立即转向）｜ `/stop`（立即停止）。\n"
        "5. **导出与归档**：`查看详情` ｜ `下载文档 [docx|md]` ｜ `确认归档 [标题]`（支持本地 / 在线 WeKnora / 双库模式）。\n"
        "6. **知识库浏览**：`查看已归档` / `/kb [关键词]` ｜ `查看归档 <编号>` ｜ `下载归档 <编号>`。\n\n"
        "---\n\n"
        "#### 📋 全部指令速查\n"
        "- **会话与排查**：`新问题` / `/reset` ｜ `/resume [编号或会话ID]`\n"
        "- **运行中控制**：`/stop` ｜ `/hint <线索>` ｜ `/steer <方向>`\n"
        "- **报告与归档**：`查看详情` / `/detail` ｜ `下载文档 [docx|md]` ｜ `确认归档 [标题]`\n"
        "- **知识库与模块**：`查看已归档` / `/kb [关键词]` ｜ `/mod`（模块目录管理）\n"
        "- **系统与运维**：`/help` ｜ `/status` ｜ `/use <引擎>` ｜ `/model <模型>` ｜ `/reload` ｜ `/metrics`"
    )


class OpsAgentOrchestrator:
    """通道无关、模型无关的核心只读运维排查编排器。"""

    def __init__(
        self,
        config: AppConfig,
        project_root: Path,
        engine_registry: EngineRegistry | None = None,
    ) -> None:
        self.config = config
        self.project_root = project_root
        self.kb = create_kb_manager(config, project_root=project_root)
        self.kb.reload()
        self.module_catalog = ModuleCatalog(project_root / "module_catalog.json")
        self.sop = SOPManager(project_root / "sop_checklist.md")
        self.sessions = SessionManager(
            kb=self.kb,
            default_ssh_user=config.default_ssh_user,
            default_ssh_password=config.default_ssh_password,
            module_catalog=self.module_catalog,
            sop_manager=self.sop,
            context_file=project_root / "session_context.json",
        )
        self.engines = engine_registry or EngineRegistry(config, project_root)
        self._semaphore = asyncio.Semaphore(config.max_concurrent_tasks)
        self._active_tasks: dict[str, asyncio.Task] = {}
        self._guidance_queues: dict[str, list[str]] = {}

    async def handle_message(self, msg: ChannelMessage, responder: ChannelResponder) -> None:
        """统一入口：处理任意上层通道传来的消息。"""
        text = (msg.text or "").strip()
        conv_key = msg.conversation_key

        # 1. 帮助手册与斜杠控制指令（/help, /status, /resume, /stop, /hint, /steer）
        if HELP_CMD_RE.match(text):
            await responder.send_final(build_help_markdown())
            return
        if text.startswith("/"):
            handled = await self._handle_slash_command(conv_key, text, responder)
            if handled:
                return

        # 2. 会话状态机（必填校验 / 追问 / 归档 / 下载文档 / 查看详情）
        action, payload = self.sessions.handle_incoming(
            conv_key,
            text,
            image_paths=msg.image_paths,
            quoted_text=msg.quoted_text,
        )

        if action in {"need_more_info", "archive_saved", "reset"}:
            await responder.send_final(str(payload))
            return

        if action == "download_doc":
            await self._handle_download_doc(conv_key, str(payload), responder)
            return

        if action == "download_archive":
            await self._handle_download_archive(str(payload), responder)
            return

        if action != "ready" or not isinstance(payload, IssueRequest):
            await responder.send_final(str(payload))
            return

        # 3. 发起异步只读排查
        if conv_key in self._active_tasks and not self._active_tasks[conv_key].done():
            await responder.send_final(
                "当前会话已有正在执行的排查任务。\n"
                "- 发送 `/hint <线索>` 可在不中断的情况下补充线索\n"
                "- 发送 `/stop` 可中止当前排查"
            )
            return

        task = asyncio.create_task(self._run_troubleshoot(conv_key, payload, responder))
        self._active_tasks[conv_key] = task
        try:
            await task
        finally:
            if self._active_tasks.get(conv_key) is task:
                self._active_tasks.pop(conv_key, None)
            self._guidance_queues.pop(conv_key, None)

    async def _handle_slash_command(self, conv_key: str, text: str, responder: ChannelResponder) -> bool:
        parts = text.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd == "/status":
            engines_desc = "\n".join(f"- `{k}`：{v}" for k, v in self.engines.list_backends().items())
            kb_source = getattr(self.kb, "source_label", str(self.config.history_kb_dir))
            await responder.send_final(
                f"### 运行状态\n"
                f"- 当前底层引擎：`{self.engines.active_backend}`\n"
                f"- 当前模型：`{self.engines.active_model}`\n"
                f"- 知识库模式：`{self.config.kb_mode}` ｜ {kb_source}（`{len(self.kb.docs)}` 篇）\n"
                f"- 并发上限：`{self.config.max_concurrent_tasks}`（活跃任务：`{len(self._active_tasks)}`）\n\n"
                f"**可用底层引擎（`/use <引擎名>` 热切换）**\n{engines_desc}\n\n"
                f"> 发送 `/help` 查看常用场景与全部指令手册"
            )
            return True

        if cmd == "/resume":
            if not arg:
                await responder.send_final(self.sessions.format_recent_sessions())
            else:
                _, msg = self.sessions.resume_session_into(conv_key, arg)
                await responder.send_final(msg)
            return True

        if cmd == "/use" and arg:
            try:
                reply = self.engines.switch_backend(arg)
            except ValueError as exc:
                reply = str(exc)
            await responder.send_final(reply)
            return True

        if cmd == "/model" and arg:
            await responder.send_final(self.engines.switch_model(arg))
            return True

        if cmd == "/mod":
            await responder.send_final(self.module_catalog.handle_wecom_command(arg))
            return True

        if cmd == "/reload":
            count = self.kb.reload()
            await responder.send_final(f"已重新加载历史知识库，共索引 `{count}` 份文档。")
            return True

        if cmd == "/metrics":
            await responder.send_final(format_metrics_summary(self.project_root))
            return True

        if cmd == "/stop":
            task = self._active_tasks.get(conv_key)
            if task and not task.done():
                task.cancel()
                await responder.send_final("已发送中止信号，正在停止当前只读排查任务。")
            else:
                await responder.send_final("当前会话没有运行中的排查任务。")
            return True

        if cmd in {"/hint", "/steer"} and arg:
            self._guidance_queues.setdefault(conv_key, []).append(f"[{cmd[1:].upper()}] {arg}")
            await responder.send_final(f"已记录补充线索，将在下一轮推理自动注入：`{arg}`")
            return True

        return False

    async def _handle_download_doc(self, conv_key: str, fmt: str, responder: ChannelResponder) -> None:
        _, detail_path, md_text = self.sessions.get_last_detail_report(conv_key)
        if not detail_path or not detail_path.exists():
            await responder.send_final("当前会话暂无可下载的排查详情报告。")
            return
        target = detail_path
        if fmt != "md":
            target = export_markdown_to_docx(
                md_text or detail_path.read_text(encoding="utf-8", errors="replace"),
                detail_path.with_suffix(".docx"),
            )
        ok = await responder.send_file(target, caption="离线排查详情报告")
        if not ok:
            await responder.send_final(f"当前通道不支持文件回传，离线报告已保存至本地：`{target}`")

    async def _handle_download_archive(self, index_arg: str, responder: ChannelResponder) -> None:
        record = self.kb.get_by_index(index_arg)
        if record is None:
            await responder.send_final(f"未找到编号为 `{index_arg}` 的归档记录，请先发送 `查看已经归档的问题`。")
            return
        ok = await responder.send_file(record.file_path, caption=f"历史归档：{record.title}")
        if not ok:
            await responder.send_final(f"当前通道不支持文件回传，归档文件位于：`{record.file_path}`")

    async def _run_troubleshoot(
        self,
        conv_key: str,
        req: IssueRequest,
        responder: ChannelResponder,
    ) -> None:
        trace_id = f"tr_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        audit_file = self.project_root / "logs" / "audit" / f"{trace_id}.jsonl"
        audit_file.parent.mkdir(parents=True, exist_ok=True)
        t_start = time.monotonic()

        def _pop_guidance() -> list[str]:
            items = self._guidance_queues.get(conv_key, [])
            self._guidance_queues[conv_key] = []
            return items

        async with self._semaphore:
            try:
                # 1. 首轮确定性并发只读预检（dry_run 模式跳过真实 SSH）
                if self.engines.active_backend != "dry_run" and req.endpoint:
                    await responder.send_progress(f"⏳ 正在执行首轮只读体检（目标：`{req.endpoint}`，部署形态：`{req.deploy_mode}`）...")
                    preflight_text = await asyncio.to_thread(
                        run_preflight_triage,
                        req=req,
                        audit_file=audit_file,
                        connect_timeout=self.config.ssh_connect_timeout,
                        command_timeout=min(self.config.ssh_command_timeout, 25),
                    )
                    if preflight_text:
                        req.preflight_summary = preflight_text

                # 2. 调用当前激活的底层推理引擎
                report = await self.engines.troubleshoot(
                    req=req,
                    on_progress=responder.send_progress,
                    audit_file=audit_file,
                    pop_guidance=_pop_guidance,
                )

                duration = int(time.monotonic() - t_start)
                archive_title = extract_archive_title(
                    report,
                    fallback=f"{'-'.join(req.modules[:2]) or 'ops'}_{req.problem[:20]}",
                )
                detail_path = save_detail_report(
                    self.project_root / "reports",
                    title=archive_title,
                    trace_id=trace_id,
                    full_markdown=report,
                )
                self.sessions.record_completed(
                    conv_key,
                    req,
                    report,
                    last_detail_path=str(detail_path),
                )
                self.sessions.set_pending_archive(
                    conv_key,
                    title=archive_title,
                    markdown_content=report,
                    modules=req.modules,
                )

                brief_card = format_wecom_brief_reply(
                    report=report,
                    endpoint=req.endpoint,
                    modules=req.modules,
                    detail_path=detail_path,
                    audit_file=audit_file,
                    duration_seconds=duration,
                    followup_round=req.followup_round,
                )
                await responder.send_final(brief_card)

                record_run_metric(
                    self.project_root,
                    trace_id=trace_id,
                    backend=self.engines.active_backend,
                    model=self.engines.active_model,
                    endpoint=req.endpoint,
                    modules=req.modules,
                    problem=req.problem,
                    is_followup=req.followup_round > 0,
                    status="ok",
                    total_seconds=round(time.monotonic() - t_start, 2),
                    audit_file=audit_file,
                )
            except asyncio.CancelledError:
                logger.info("排查任务已中止: %s", trace_id)
                raise
            except Exception as exc:
                logger.exception("排查执行异常: %s", exc)
                await responder.send_final(f"排查执行过程中出现异常：{exc}")
