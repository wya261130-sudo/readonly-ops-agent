# 只读安全红线、多级跳转与三层收敛预算

## 1. 代码级只读白名单红线
`scripts/readonly_ssh.py` 在发送 SSH 命令前强制执行静态校验，以下操作全部硬拦截：
- **文件/权限修改**：`rm`、`mv`、`cp`、`touch`、`mkdir`、`chmod`、`chown`、`tee`、`sed -i`、`dd`、`truncate`
- **进程/服务变更**：`kill`、`pkill`、`systemctl restart/stop/start`、`service ... restart`、`reboot`、`shutdown`
- **数据库写操作**：`INSERT`、`UPDATE`、`DELETE`、`DROP`、`ALTER`、`TRUNCATE`、`CREATE`、`GRANT`、`FLUSH`、`SET`
- **容器/K8s 写操作**：`docker rm/stop/restart/kill/run`、`kubectl apply/delete/patch/edit/scale/rollout`
- **输出重定向**：禁止 `>`、`>>` 写入任何文件；仅允许无害的 `2>/dev/null` 丢弃标准错误。

## 2. 可控多级跳转规则
| 部署形态 (`--deploy-mode`) | 默认步数预算 (`--max-calls`) | 是否允许 `--hops` | 典型跳转写法 |
| :--- | :---: | :---: | :--- |
| `single`（单机） | `50` | 禁止（硬拦截） | — |
| `dual`（主备双机） | `75` | 允许（≤3 跳） | `--hops "master"` / `--hops "slave,docker:app"` |
| `multi`（多机跳板） | `100` | 允许（≤3 跳） | `--hops "10.0.1.11,10.0.1.12"` |
| `cluster`（Docker/K8s） | `100` | 允许（≤3 跳） | `--hops "node1,k8s:prod/pod-0"` |

## 3. 三层收敛预算规则
1. **已用 50% 步数**：强制做一次阶段性假设收敛，淘汰已证伪猜想，只保留 Top-2 最可能根因；
2. **已用 80% 步数**：停止发散式新查，只补充能够一锤定音的关键证据（或明确区分“已证实”与“待核实”）；
3. **剩余 ≤3 步**：立刻整理完整证据并按 `report-template.md` 输出阶段性/最终报告，并给出下一步可授权的定向深挖方向。
