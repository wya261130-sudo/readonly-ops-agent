---
name: readonly-ops-triage
description: >-
  Strictly read-only remote troubleshooting skill for Linux/Docker/Kubernetes
  production and staging environments. Use when the user asks to investigate
  logs, databases, service faults, alarms, or anomalies on a remote host via SSH,
  especially when strict read-only safety, step-budget convergence, and
  code-repository root-cause clues are required.
---

# Readonly Ops Triage (代码级只读线上排查专家)

本 Skill 将远程运维排查封装为**代码级强制只读、低噪音、强收敛**的标准作业流程（SOP），适用于单机、主备双机、多机跳板机与 Docker/K8s 容器化集群环境。

## 铁律（不可违反）

1. **严禁直接执行裸 `ssh` 或任何修改远端状态的命令**：所有远端排查必须通过 [readonly_ssh.py](./scripts/readonly_ssh.py) 执行，由代码层只读白名单硬拦截 `rm`、`sed -i`、`chmod`、`restart`、`DELETE`/`UPDATE`/`INSERT`、`kubectl delete/apply` 与文件重定向。
2. **禁止盲目发散**：严格遵守按部署形态分级的步数预算（单机 `50` / 双机 `75` / 多机或容器集群 `100`）与三层收敛规则（详见 [safety-and-convergence.md](./references/safety-and-convergence.md)）。
3. **证据驱动**：结论必须引用真实命令输出（日志时间戳、错误文案、源码文件名与行号、SQL 结果），禁止凭空猜测。

## 标准 5 步排查流程

### Step 1：确认排查要素与部署形态
- 确认目标环境（`IP:Port`、SSH 凭据或跳板路径）、现象描述与附加线索（设备 ID / 测点 ID / 报错时间点 / 截图）。
- 判定部署形态：`single`（单机）｜`dual`（主备双机）｜`multi`（多机跳板）｜`cluster`（Docker/K8s 容器集群）。
- **单机模式严禁开启多级跳转**；仅在 `dual` / `multi` / `cluster` 模式下通过 `--hops` 开放最多 3 跳只读跳转。

### Step 2：模块快速定位（0 Token 纯代码路由）
若工作目录存在 `module_catalog.json`，先运行 [route_modules.py](./scripts/route_modules.py) 根据现象反推目标微服务与日志路径：
```bash
python scripts/route_modules.py --catalog module_catalog.json --query "<用户问题描述>"
```

### Step 3：首轮并发只读体检
优先以 3~5 条轻量只读命令快速摸清现场基线：
- 系统资源与磁盘：`df -h && free -m`
- 目标进程与版本：`ps -ef | grep -i <module> | head -n 20`
- 最新异常日志：`grep -aE "FATAL|panic|ERROR" /opt/log/<module>.log 2>/dev/null | tail -n 50`
- 若为 `cluster` 模式，先看容器/Pod 状态：`docker ps --format "table {{.Names}}\t{{.Status}}"` 或 `kubectl get pods -A`

### Step 4：通过只读网关定向深挖
使用 [readonly_ssh.py](./scripts/readonly_ssh.py) 执行单条只读命令（若包含复杂引号/SQL/正则，务必使用 `--cmd-b64 <UTF-8 Base64>` 零转义传参）：
```bash
python scripts/readonly_ssh.py \
  --endpoint <IP:PORT> --user <USER> --password <PASS> \
  --deploy-mode <single|dual|multi|cluster> \
  --max-calls <50|75|100> \
  --audit-file logs/audit/triage.jsonl \
  --cmd "<只读命令>"
```
- 多级跳转示例（仅非单机模式）：附加 `--hops "master,docker:alarm-engine"` 或 `--hops "node1,k8s:prod/pod-0"`。
- 单条命令硬超时 `60s`，超时后立即缩小查询范围（加时间窗口、`tail -n`、`LIMIT`），不要反复重试全表/全文件扫描。

### Step 5：按标准模板输出两段式报告
严格按照 [report-template.md](./references/report-template.md) 输出：
1. **第一部分：结论与根因摘要**（含 `归档标题`、一句话结论、核心根因、只读验证建议）；
2. **第二部分：详细证据与代码仓库定位线索**（精确日志文案、源码文件/行号、数据表/配置项 Key、建议代码仓检索方向）。
