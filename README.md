# wecom-ops-bot · 企业微信「代码级只读」运维排查 Agent

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](./LICENSE)
[![Read-Only Guard](https://img.shields.io/badge/Security-100%25%20Read--Only-brightgreen.svg)](#二核心安全与工程特性)

基于**企业微信智能机器人 API 长连接（WebSocket）**的**代码级强制只读**线上/测试环境智能运维排查助手。

无需公网 IP、无需开放回调端口、无需改造现有业务系统；支持多大模型后端热切换、首轮并发体检、纯代码标签反向路由、多级跳转（SSH / Docker / K8s）、群聊引用截图 AES 解密、按需导出 Word 离线报告以及 Windows 桌面图形化控制台（可一键编译为独立 `.exe`）。

---

## 一、整体架构

```mermaid
flowchart LR
    U["企业微信（群聊 @ / 引用截图 / 私聊）"] <-->|WebSocket 长连接 + 流式卡片| WC["wecom_client.py\n鉴权/心跳/AES图片解密/文件分片上传"]
    WC --> SM["session_manager.py\n必填校验/24h追问/归档浏览/部署形态识别"]
    SM --> MC["module_catalog.py\n纯代码标签反向路由 (IDF+同义词)"]
    SM --> PF["preflight.py\n首轮并发只读体检包 (3~6s)"]
    SM --> BK["backends/\nlocal_ls / openai_compat / codex / dry_run"]
    BK --> SSH["readonly_ssh.py\n代码级只读白名单 + 60s硬超时 + 三层预算 + 多级跳转"]
    SSH --> ENV["目标环境（单机 / 双机 / 多机 / 容器集群）"]
    BK --> RF["report_formatter.py\n精简企微卡片 + 完整详情落盘 + Word(.docx)导出"]
    GUI["gui.py / launcher.py\nTkinter 控制台 & PyInstaller 桌面 EXE"] --> WC
```

---

## 二、核心安全与工程特性

1. **100% 代码级只读安全网关（`readonly_ssh.py`）**
   - 不依赖大模型“自觉”，所有远端命令在执行前必须通过代码层 AST/正则只读白名单校验；
   - 严禁任何写操作（`rm`、`sed -i`、`chmod`、`restart`、`DELETE`/`UPDATE`/`INSERT`、`kubectl delete/apply`、输出重定向 `>` 等，仅放行无害的 `2>/dev/null`）；
   - Paramiko 非阻塞轮询 + **60s 单命令硬超时**，彻底杜绝大日志卡死；支持 `--cmd-b64` Base64 传参规避 Windows PowerShell 引号转义问题；
   - 每条命令均落盘 JSONL 审计日志（自动脱敏 SSH/MySQL 密码）。

2. **可控多级跳转与分级步数预算**
   - 自动识别部署形态：`single`（单机 50 步）、`dual`（主备双机 75 步）、`multi` / `cluster`（多机与 K8s/Docker 集群 100 步）；
   - 仅在 `dual` / `multi` / `cluster` 模式下开放最多 3 跳只读跳转（支持 `SSH -> SSH`、`docker:<容器>`、`k8s:<ns>/<pod>`），单机模式硬拦截；
   - 50% / 80% / ≤3 步三层收敛预算提示，防止 AI 陷入无意义发散排查。

3. **首轮确定性并发体检 + Layer 0 日志降噪**
   - 触发排查后先由代码并发采集磁盘、内存、进程、版本、`FATAL/panic` 关键字与容器状态（3~6 秒完成，不消耗大模型步数）；
   - 智能日志压缩：仅对 >3000 字符的非结构化日志降噪，SQL 结果、配置文件与短 grep 100% 原样保留。

4. **纯代码模块标签反向路由（`module_catalog.py`）**
   - 内置倒排索引 + IDF 加权 + 同义词归一化，根据用户自然语言现象 0 Token 秒级反推目标微服务模块与日志路径；支持在企微直接通过 `/mod` 维护与测试。

5. **企微交互体验优化**
   - **群聊引用截图 + 私聊发图**：支持直接解析企业微信 `image` / `mixed` / `quote` 回调，自动完成 **AES-256-CBC** 媒体解密并交给多模态模型识图；
   - **精简卡片 + 按需离线文档**：企微回复仅展示「结论 + 根因 + 建议」（防刷屏），完整证据与代码仓库定位线索自动落盘，回复 `下载文档` 即可接收离线 Word（`.docx`）或 Markdown 文件；
   - **24 小时连续追问 & 本地归档库**：支持同会话连续追问、随时纯本地秒查 `查看已经归档的问题` 以及 `确认归档 [自定义标题]`。

6. **多引擎热切换 + 桌面 GUI 控制台**
   - 支持 **OpenAI 兼容 API**（DeepSeek / 通义千问 / OpenAI / 私有化 vLLM）、**Antigravity 桌面端（`local_ls`）**、**Codex CLI** 与 **Dry-Run 联调模式**；
   - 内置 Tkinter 图形化配置窗口，可一键编译为桌面独立 `企微运维机器人.exe`。

---

## 三、目录结构

```text
wecom-ops-bot/
├── src/wecom_ops_bot/
│   ├── gui.py                 # 桌面图形化配置与启停控制台（Tkinter）
│   ├── app.py                 # 核心编排入口（企微长连接 + CLI 调试）
│   ├── wecom_client.py        # 企微 WebSocket 长连接、流式回复、AES 图片解密、文件分片上传
│   ├── readonly_ssh.py        # 代码级只读 SSH 白名单、60s 硬超时、多级跳转、Base64 防转义
│   ├── preflight.py           # 首轮确定性并发只读体检包
│   ├── log_compressor.py      # Layer 0 零 Token 日志降噪压缩
│   ├── session_manager.py     # 必填项校验、24h 追问上下文、图片暂存、归档浏览
│   ├── report_formatter.py    # 企微精简结论卡片、完整详情落盘与 Word (.docx) 导出
│   ├── kb_manager.py          # 历史归档检索、去重查重、纯本地归档列表浏览
│   ├── sop_manager.py         # 固定核查清单与只读命令自动提炼
│   ├── module_catalog.py      # 模块资产与业务标签目录（支持纯代码反向路由与 /mod CRUD）
│   ├── audit_log.py           # 全链路只读操作审计与密码脱敏
│   ├── metrics.py             # 分阶段耗时与 SSH 命中率指标采集
│   └── backends/              # 可插拔推理后端（local_ls / openai_compat / codex / layered / dry_run）
├── scripts/
│   ├── setup.ps1              # 一键创建 .venv 并安装依赖（需 Python 3.11+）
│   ├── build_exe.ps1          # 一键编译桌面 GUI 可执行文件
│   ├── launcher.py            # 统一入口（GUI / --headless / --readonly-ssh / --sync-ls）
│   └── sync_ls_env.py         # Antigravity SessionStart Hook 自动同步脚本
├── tests/test_core.py         # 61 项核心单元测试套件
├── module_catalog.json        # 模块日志/接口/上下游地图示例（已脱敏）
├── sop_checklist.md           # 现场只读固定核查清单示例
├── .env.example               # 环境变量配置模板（不含任何真实密钥）
├── 使用与对接手册.md            # 完整部署、对接与日常使用手册
└── pyproject.toml             # Python 项目与依赖声明
```

---

## 四、快速上手（Python 3.11+）

### 方式 1：Windows 双击一键启动（推荐）
1. 双击 **`1_一键安装依赖.bat`**（自动创建 `.venv` 并安装全部依赖）；
2. 双击 **`2_启动机器人控制台.bat`** 打开图形化配置窗口；
3. 在窗口中填写：
   - **企业微信对接**：`Bot ID`、`Bot Secret`（企业微信管理后台 → 智能机器人 → API 长连接模式获取）；
   - **排查模型配置**：选择 `OpenAI / DeepSeek / 通义千问 API`、`Antigravity 桌面端` 或 `Codex CLI`；
   - （可选）在第二页签配置默认 SSH 凭据、历史归档目录与步数上限；
4. 点击 **「▶ 启动机器人」** 即可上线。

### 方式 2：命令行运行（Windows / Linux / macOS）
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"

cp .env.example .env
# 编辑 .env 填入 WECOM_BOT_ID、WECOM_BOT_SECRET 及模型 API Key

# 启动命令行模式
python -m wecom_ops_bot.app --mode wecom

# 运行全部单元测试
pytest -q
```

### 方式 3：编译为 Windows 桌面独立 `.exe`
双击 **`3_编译桌面EXE.bat`**（或运行 `scripts/build_exe.ps1`），将在桌面生成独立的 **`企微运维机器人.exe`**。

---

## 五、企业微信常用指令

| 场景 | 指令 / 用法 |
| :--- | :--- |
| **发起排查** | 发送包含 `环境信息`、`问题`、`需求` 的消息（可自由附加 `设备ID`、`测点ID`、`双机`、`容器集群` 等任意条件） |
| **带图排查** | 私聊直接先发截图再发文字；群聊右键**引用报错截图**再 `@机器人` |
| **追问与文档** | 直接回复继续追问 ｜ `下载文档`（获取 Word `.docx`）｜ `下载文档 md` ｜ `查看详情` |
| **知识库归档** | `查看已经归档的问题` ｜ `查看归档 <编号>` ｜ `下载归档 <编号>` ｜ `确认归档 [自定义标题]` |
| **运行中控制** | `/stop`（中止排查）｜ `/hint <线索>` ｜ `/steer <切换方向>` ｜ `/fetch <会话前8位>` |
| **管理与路由** | `/status` ｜ `/use <后端>` ｜ `/model <模型>` ｜ `/mod match <现象>` ｜ `/metrics` ｜ `/reload` |

更多详细配置与排错指南请查阅 [使用与对接手册.md](./使用与对接手册.md)。

---

## 六、安全声明与许可

- 本项目内置的所有模块名（`alarm-engine`、`topo-builder`、`device-model` 等）、IP（`10.0.0.10`）与凭据均为通用脱敏示例；
- 生产环境接入前请务必先使用专用只读系统账号与数据库只读账号，并在测试环境验证 `tests/test_core.py` 全部通过；
- 本项目基于 [MIT License](./LICENSE) 开源。
