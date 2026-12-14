# readonly-ops-agent

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](./LICENSE)
[![Architecture: Pluggable](https://img.shields.io/badge/Architecture-Swappable%20Channels%20%26%20LLMs-purple.svg)](#一六边形双层可插拔架构)
[![Security: 100% Read-Only](https://img.shields.io/badge/Security-Code--Level%20Read--Only-brightgreen.svg)](#二核心主体能力core)

**上下双层可插拔、代码级强制只读的 AIOps 运维排查核心框架。**

本项目的核心设计原则是**“只读排查主体居中，上层对接层与底层模型层完全解耦、自由替换”**：
- **上层接入通道（`channels/`）可插拔**：内置 `CLI`（零配置体验）、`WeCom`（企业微信长连接）、`Webhook`（通用 HTTP JSON 接口），并提供 `Feishu`（飞书）、`DingTalk`（钉钉）适配模板；实现 `BaseChannel` 即可在 15 行代码内接入任何 IM、工单系统或自建运维平台。
- **底层大模型引擎（`engines/`）可插拔**：内置 `openai_compat`（支持 DeepSeek / Qwen / GPT / Ollama / vLLM）、`cli_agent`、`codex`、`local_ls`、`layered`、`dry_run`；实现 `BaseTroubleshootEngine` 并注册到 `EngineRegistry` 即可接入任意自研/私有大模型或 Agent 框架，支持运行时 `/use` 热切换。

---

## 一、六边形双层可插拔架构

```mermaid
flowchart TB
    subgraph Channels["上层对接层 (channels/) — 实现 BaseChannel 自由替换"]
        C1["CLIChannel\n本地终端零配置"]
        C2["WeComChannel\n企微长连接/AES识图/离线Word"]
        C3["WebhookChannel\nHTTP JSON / 工单 / 告警平台"]
        C4["Feishu / DingTalk / 自定义 IM"]
    end

    subgraph Core["核心只读排查主体 (core/) — 通道无关、模型无关"]
        ORCH["OpsAgentOrchestrator\n统一编排器 · 并发控制 · 运行中 /stop /hint /steer"]
        SM["SessionManager\n状态机 · 24h 连续追问 · 图片暂存 · 归档浏览"]
        MC["ModuleCatalog\n纯代码标签反向路由 (IDF + 同义词)"]
        PF["Preflight\n首轮确定性并发只读体检包 (3~6s)"]
        SSH["ReadOnlySSH\n代码级只读白名单 · 60s硬超时 · 多级跳转 · 三层预算"]
        LC["LogCompressor + ReportFormatter + KB + Audit"]
        ORCH --- SM & MC & PF & SSH & LC
    end

    subgraph Engines["底层模型层 (engines/) — 实现 BaseTroubleshootEngine 自由替换"]
        E1["OpenAICompatBackend\nDeepSeek / Qwen / GPT / Ollama / vLLM"]
        E2["CLIAgentBackend / CodexCLIBackend"]
        E3["LocalLSBackend / LayeredPipeline"]
        E4["DryRunBackend / 自定义私有 LLM"]
    end

    Channels <-->|"ChannelMessage / ChannelResponder"| Core
    Core <-->|"EngineRegistry.troubleshoot()"| Engines
    SSH -->|"100% 只读 SSH / Docker / K8s"| ENV["目标环境（单机 / 双机 / 多机 / 容器集群）"]
```

---

## 二、核心主体能力（`core/`）

1. **代码级 100% 只读安全网关（`core/readonly_ssh.py`）**
   - 不依赖大模型自觉，每条远端命令必须通过代码层只读白名单校验，硬拦截 `rm`、`sed -i`、`chmod`、`restart`、`DELETE`/`UPDATE`/`INSERT`、`kubectl delete/apply`、文件写入重定向等（仅放行无害 `2>/dev/null`）；
   - Paramiko 非阻塞轮询 + **60s 硬超时防死锁**；支持 `--cmd-b64` Base64 传参规避引号转义；
   - 按部署形态自动开放可控多级跳转（最多 3 跳，支持 `SSH -> SSH`、`docker:<容器>`、`k8s:<ns>/<pod>`，单机模式严禁跳转）与分级步数预算（单机 50 / 双机 75 / 多机与集群 100）；
   - 全链路 JSONL 审计日志自动脱敏密码。
2. **首轮确定性并发体检 + Layer 0 零 Token 降噪（`core/preflight.py`, `core/log_compressor.py`）**
   - 触发排查后 3~6s 内并发采集资源、进程、版本、最新 `FATAL/panic` 与容器列表，不消耗大模型步数；
   - 仅对 >3000 字符的非结构化日志降噪，SQL/配置/短 grep 100% 保留原文。
3. **纯代码模块标签反向路由（`core/module_catalog.py`）**
   - 基于倒排索引 + IDF 加权 + 同义词归一化，从自然语言现象 0 Token 反推目标模块与日志路径。
4. **精简结论 + 离线 Word 报告 + 24h 连续追问（`core/session_manager.py`, `core/report_formatter.py`）**
   - 输出「精简结论卡片 + 落盘完整证据与代码仓库定位线索」，支持按需导出 `.docx` / `.md` 离线报告与纯本地归档检索。

---

## 三、目录结构

```text
readonly-ops-agent/
├── src/readonly_ops_agent/
│   ├── app.py                     # 统一启动入口（--channel / --engine / --list-plugins）
│   ├── config.py                  # 环境变量配置中心
│   ├── core/                      # 【核心主体】通道无关、模型无关
│   │   ├── orchestrator.py        # 核心编排器 OpsAgentOrchestrator
│   │   ├── readonly_ssh.py        # 代码级只读 SSH 白名单、多级跳转、三层收敛预算
│   │   ├── preflight.py           # 首轮并发只读体检
│   │   ├── session_manager.py     # 会话状态机、24h 追问、归档浏览
│   │   ├── module_catalog.py      # 纯代码标签反向路由
│   │   ├── log_compressor.py      # Layer 0 日志压缩
│   │   ├── report_formatter.py    # 精简卡片 + Word (.docx) 导出
│   │   ├── kb_manager.py          # 历史知识库检索与去重
│   │   ├── sop_manager.py         # 固定只读核查清单
│   │   ├── audit_log.py           # 只读审计日志与密码脱敏
│   │   └── metrics.py             # 耗时与成功率指标采集
│   ├── channels/                  # 【上层对接层】实现 BaseChannel 自由替换
│   │   ├── base.py                # BaseChannel / ChannelMessage / ChannelResponder / ChannelRegistry
│   │   ├── cli_channel.py         # 零配置终端交互通道
│   │   ├── wecom_channel.py       # 企业微信智能机器人长连接通道（含 AES 识图与文件发送）
│   │   ├── webhook_channel.py     # 通用 HTTP JSON Webhook 通道
│   │   └── templates.py           # 飞书 / 钉钉适配模板
│   └── engines/                   # 【底层模型层】实现 BaseTroubleshootEngine 自由替换
│       ├── base.py                # BaseTroubleshootEngine 抽象基类与系统提示词契约
│       ├── registry.py            # EngineRegistry 注册中心与运行时热切换
│       ├── openai_compat_backend.py # OpenAI 兼容协议（DeepSeek/Qwen/GPT/Ollama/vLLM）
│       ├── cli_agent_backend.py   # 外部 CLI Agent / Codex 适配
│       ├── antigravity_backends.py # 本地桌面端 / DryRun 适配
│       └── layered_backend.py     # 多模型三层漏斗协同引擎
├── tests/
│   ├── test_core.py               # 60 项核心安全、路由、状态机与协议单元测试
│   └── test_pluggable_architecture.py # 上下双层自定义插件端到端测试
├── module_catalog.json            # 模块资产与标签示例（已脱敏）
├── sop_checklist.md               # 只读核查清单示例
├── .env.example                   # 环境变量配置模板
└── pyproject.toml
```

---

## 四、快速开始

```bash
# 1. 安装依赖（Python 3.11+）
python -m venv .venv
# Windows: .venv\Scripts\activate  |  Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"

# 2. 查看当前已注册的所有上层通道与底层引擎
python -m readonly_ops_agent.app --list-plugins

# 3. 零配置体验（CLI 通道 + DryRun 引擎）
python -m readonly_ops_agent.app --channel cli --engine dry_run

# 4. 接入真实大模型（如 DeepSeek / 通义千问 / 本地 Ollama）+ 任意通道
cp .env.example .env
# 在 .env 中填入 OPENAI_BASE_URL / OPENAI_API_KEY / OPENAI_MODEL
python -m readonly_ops_agent.app --channel webhook --engine openai_compat
# 或接入企业微信：
python -m readonly_ops_agent.app --channel wecom --engine openai_compat

# 5. 运行全部单元测试
pytest -q
```

---

## 五、如何扩展自定义通道与自定义模型？

### 1. 接入自定义上层通道（如 Slack / 飞书 / 自建 Web）
```python
from readonly_ops_agent.channels import BaseChannel, ChannelMessage, ChannelResponder, MessageCallback

class MyChannel(BaseChannel):
    name = "my_im"
    description = "自建 IM 平台通道"

    async def start(self, on_message: MessageCallback) -> None:
        # 收到外部事件后构造 ChannelMessage 和 ChannelResponder，交给核心编排器即可
        msg = ChannelMessage(channel=self.name, conversation_key="room:1", sender_id="u1", text="...")
        await on_message(msg, my_responder)
```

### 2. 接入自定义底层模型引擎（如 Anthropic / 自研 Agent / LangGraph）
```python
from readonly_ops_agent.engines import BaseTroubleshootEngine, EngineRegistry

class MyLLMEngine(BaseTroubleshootEngine):
    name = "my_llm"
    description = "自定义大模型引擎"

    async def troubleshoot(self, req, model: str, on_progress=None, **kwargs) -> str:
        # 调用你的模型完成只读排查，返回 Markdown 报告即可
        return "## 结论与根因摘要\n- **结论**：..."

engines = EngineRegistry(config, project_root)
engines.register(MyLLMEngine())
engines.switch_backend("my_llm")
```

完整端到端可运行示例请直接参考 [tests/test_pluggable_architecture.py](./tests/test_pluggable_architecture.py)。

---

## 六、作为独立 Agent Skill 复用（`.agents/skills/readonly-ops-triage`）

如果你不想部署常驻机器人，只希望在 **Antigravity / Claude Code / Codex** 等 Coding Agent 中直接复用这套「只读 SSH + 模块路由 + 三层收敛 + 代码线索报告」方法论，仓库已将核心能力抽离为开箱即用的独立 Skill：

```text
.agents/skills/readonly-ops-triage/
├── SKILL.md                           # 标准 5 步只读排查 SOP 与铁律
├── scripts/
│   ├── readonly_ssh.py                # 独立自包含只读 SSH 执行器（仅依赖 paramiko）
│   └── route_modules.py               # 零依赖纯代码模块标签反向路由脚本
└── references/
    ├── report-template.md             # 两段式报告 + 代码仓库定位线索模板
    └── safety-and-convergence.md      # 只读安全红线、多级跳转与三层收敛预算说明
```

直接将该目录复制到 `~/.gemini/config/skills/readonly-ops-triage/`（或留在任意项目的 `.agents/skills/` 下）即可被 Agent 自动发现与按需加载。

---

## 七、开源许可

本项目基于 [MIT License](./LICENSE) 开源。所有内置示例配置、模块名与 IP 均为通用脱敏数据。
