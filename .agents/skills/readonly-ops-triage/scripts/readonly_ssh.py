#!/usr/bin/env python3
"""独立自包含的代码级只读 SSH 执行器（Skill 专用，仅依赖 paramiko）。

安全能力：
- 代码级只读白名单校验（硬拦截写文件、改配置、重启进程、SQL/K8s 写操作，仅放行 2>/dev/null）
- 非阻塞轮询 + 60s 硬超时防死锁
- --cmd-b64 Base64 传参避免 PowerShell 引号转义
- 可控多级跳转（仅 dual/multi/cluster 开放，最多 3 跳，支持 SSH/Docker/K8s）
- 三层收敛步数预算提示（50% / 80% / <=3）与 JSONL 脱敏审计落盘
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import shlex
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import paramiko
except ImportError as exc:
    raise SystemExit("缺少依赖 paramiko，请先执行: pip install paramiko") from exc


class ReadOnlyCommandError(ValueError):
    """命令未通过代码级只读安全校验时抛出。"""


FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("文件写入重定向", re.compile(r"(?<!2)>(?!\s*/dev/null)|>>|<<")),
    ("破坏性文件/权限操作", re.compile(r"(?:^|[;&|]\s*)(?:rm|mv|cp|touch|mkdir|rmdir|chmod|chown|chgrp|ln|dd|truncate|shred|mkfs|tee)\b")),
    ("原地编辑", re.compile(r"\bsed\b[^\n;|&]*\s-i\b|\bperl\b[^\n;|&]*\s-i\b")),
    ("进程/服务变更", re.compile(r"(?:^|[;&|]\s*)(?:kill|killall|pkill|reboot|shutdown|halt|poweroff|init)\b|\b(?:systemctl|service)\s+(?:start|stop|restart|reload|enable|disable|mask)\b")),
    ("包管理变更", re.compile(r"(?:^|[;&|]\s*)(?:apt|apt-get|yum|dnf|rpm|pip|pip3|npm|dpkg)\s+(?:install|remove|purge|upgrade|uninstall)\b")),
    ("数据库写操作", re.compile(r"\b(?:INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|DROP\s+(?:TABLE|DATABASE|INDEX)|ALTER\s+TABLE|TRUNCATE\s+TABLE|CREATE\s+(?:TABLE|DATABASE|USER)|GRANT\s+|REVOKE\s+|FLUSH\s+|SET\s+GLOBAL)\b", re.IGNORECASE)),
    ("容器/K8s 写操作", re.compile(r"\bdocker\s+(?:rm|rmi|stop|kill|restart|start|run|exec\s+.*(?:rm|kill|sed\s+-i)|compose\s+(?:up|down|restart))\b|\bkubectl\s+(?:apply|delete|create|patch|edit|replace|scale|rollout|drain|cordon|uncordon|taint|label|annotate)\b")),
    ("压缩包写盘或命令执行", re.compile(r"\btar\b[^\n;|&]*(?:-[^\s]*[cruAI]|--create|--append|--update|--delete|--to-command|--checkpoint-action)|\btcpdump\b[^\n;|&]*\s-[wWCGz]\b")),
)

SAFE_HOP_RE = re.compile(r"^[A-Za-z0-9._:@/-]+$")
SLOW_SCAN_RE = re.compile(r"(?:^|[|]\s*)(?:timeout\s+\S+\s+)?(?:zgrep|zcat|xzcat|bzcat|tar|unzip|gzip)\b")


def redact_secrets(text: str) -> str:
    text = re.sub(r"(-p['\"]?)([^'\"\s]+)(['\"]?)", r"\1***\3", text)
    text = re.sub(r"(password\s*[=:]\s*)(\S+)", r"\1***", text, flags=re.IGNORECASE)
    return text


def validate_readonly_command(command: str) -> str:
    cmd = (command or "").strip()
    if not cmd:
        raise ReadOnlyCommandError("命令不能为空")
    if "\n" in cmd or "\r" in cmd:
        raise ReadOnlyCommandError("每次仅允许执行单行只读命令")
    for label, pattern in FORBIDDEN_PATTERNS:
        if pattern.search(cmd):
            raise ReadOnlyCommandError(f"安全拦截：检测到禁止的写操作（{label}）")
    return cmd


def build_multihop_command(inner_cmd: str, hops: list[str], deploy_mode: str) -> tuple[str, str]:
    validate_readonly_command(inner_cmd)
    if not hops:
        return inner_cmd, "direct"
    if deploy_mode == "single":
        raise ReadOnlyCommandError("安全拦截：单机模式（single）严禁多级跳转，仅 dual/multi/cluster 模式开放。")
    if len(hops) > 3:
        raise ReadOnlyCommandError(f"安全拦截：多级跳转最多允许 3 跳，当前请求 {len(hops)} 跳。")

    wrapped = inner_cmd
    for hop in reversed(hops):
        h = hop.strip()
        if not h or not SAFE_HOP_RE.match(h):
            raise ReadOnlyCommandError(f"安全拦截：非法跳转目标 `{hop}`")
        if h.startswith("docker:"):
            cname = h[len("docker:"):]
            wrapped = f"docker exec {shlex.quote(cname)} sh -c {shlex.quote(wrapped)}"
        elif h.startswith("k8s:"):
            target = h[len("k8s:"):]
            if "/" in target:
                ns, pod = target.split("/", 1)
                wrapped = f"kubectl exec -n {shlex.quote(ns)} {shlex.quote(pod)} -- sh -c {shlex.quote(wrapped)}"
            else:
                wrapped = f"kubectl exec {shlex.quote(target)} -- sh -c {shlex.quote(wrapped)}"
        else:
            host_part = h
            port_flag = ""
            if ":" in h:
                host_part, port_str = h.rsplit(":", 1)
                if not port_str.isdigit():
                    raise ReadOnlyCommandError(f"安全拦截：非法跳转端口 `{hop}`")
                port_flag = f" -p {port_str}"
            wrapped = f"ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8{port_flag} {shlex.quote(host_part)} {shlex.quote(wrapped)}"

    return wrapped, " -> ".join(hops)


def parse_endpoint(endpoint: str, default_port: int = 22) -> tuple[str, int]:
    ep = endpoint.strip()
    if ":" in ep:
        host, port_str = ep.rsplit(":", 1)
        return host.strip(), int(port_str)
    return ep, default_port


def count_audit_calls(audit_file: Path | None) -> int:
    if not audit_file or not audit_file.exists():
        return 0
    return sum(1 for line in audit_file.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip())


def append_audit(audit_file: Path | None, entry: dict) -> None:
    if not audit_file:
        return
    audit_file.parent.mkdir(parents=True, exist_ok=True)
    with audit_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def exec_readonly_ssh(
    *,
    host: str,
    port: int,
    user: str,
    password: str,
    command: str,
    connect_timeout: int = 10,
    command_timeout: int = 60,
) -> tuple[int, str, str]:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(
            hostname=host,
            port=port,
            username=user,
            password=password or None,
            timeout=connect_timeout,
            banner_timeout=connect_timeout,
            auth_timeout=connect_timeout,
        )
        transport = client.get_transport()
        if transport is None:
            raise RuntimeError("SSH transport 未就绪")
        chan = transport.open_session()
        chan.exec_command(command)

        eff_timeout = max(command_timeout, 180) if SLOW_SCAN_RE.search(command) else command_timeout
        out_chunks: list[bytes] = []
        err_chunks: list[bytes] = []
        deadline = time.monotonic() + eff_timeout
        while True:
            while chan.recv_ready():
                out_chunks.append(chan.recv(65536))
            while chan.recv_stderr_ready():
                err_chunks.append(chan.recv_stderr(65536))
            if chan.exit_status_ready() and not chan.recv_ready() and not chan.recv_stderr_ready():
                break
            if time.monotonic() > deadline:
                chan.close()
                raise TimeoutError(f"只读命令超过 {eff_timeout}s 硬超时已主动终止，请缩小检索范围。")
            time.sleep(0.05)

        exit_code = chan.recv_exit_status()
        stdout = b"".join(out_chunks).decode("utf-8", errors="replace")
        stderr = b"".join(err_chunks).decode("utf-8", errors="replace")
        return exit_code, stdout, stderr
    finally:
        client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="代码级只读 SSH 执行器（Skill 独立版）")
    parser.add_argument("--endpoint", required=True, help="目标 IP 或 IP:PORT")
    parser.add_argument("--user", default="root")
    parser.add_argument("--password", default="")
    parser.add_argument("--cmd", default="", help="只读命令")
    parser.add_argument("--cmd-b64", default="", help="UTF-8 Base64 编码的只读命令（零转义推荐）")
    parser.add_argument("--deploy-mode", default="single", choices=["single", "dual", "multi", "cluster"])
    parser.add_argument("--hops", default="", help="逗号分隔的多级跳转路径（最多 3 跳，如 master,docker:app）")
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--max-calls", type=int, default=50)
    parser.add_argument("--audit-file", default="")
    args = parser.parse_args()

    raw_cmd = base64.b64decode(args.cmd_b64).decode("utf-8") if args.cmd_b64 else args.cmd
    hops = [h.strip() for h in args.hops.split(",") if h.strip()]
    audit_path = Path(args.audit_file) if args.audit_file else None
    used = count_audit_calls(audit_path)

    if args.max_calls > 0 and used >= args.max_calls:
        print(json.dumps({"ok": False, "error": f"已达到本轮只读步数上限 ({used}/{args.max_calls})，请立刻收敛并输出报告。"}, ensure_ascii=False))
        sys.exit(2)

    try:
        final_cmd, route = build_multihop_command(raw_cmd, hops, args.deploy_mode)
    except ReadOnlyCommandError as exc:
        append_audit(audit_path, {"ts": datetime.now().isoformat(), "status": "BLOCKED", "cmd": redact_secrets(raw_cmd), "error": str(exc)})
        print(json.dumps({"ok": False, "blocked": True, "error": str(exc)}, ensure_ascii=False))
        sys.exit(3)

    host, port = parse_endpoint(args.endpoint)
    try:
        code, stdout, stderr = exec_readonly_ssh(
            host=host,
            port=port,
            user=args.user,
            password=args.password,
            command=final_cmd,
            command_timeout=args.timeout,
        )
        used_now = used + 1
        remaining = max(0, args.max_calls - used_now) if args.max_calls > 0 else -1
        budget_notice = ""
        if args.max_calls > 0:
            ratio = used_now / args.max_calls
            if remaining <= 3:
                budget_notice = f"剩余仅 {remaining} 步，请立刻整理现有证据并输出最终报告！"
            elif ratio >= 0.8:
                budget_notice = f"已消耗 {int(ratio*100)}% 步数，请停止发散并收敛到核心根因。"
            elif ratio >= 0.5:
                budget_notice = f"已消耗 {int(ratio*100)}% 步数，请做一次阶段性假设收敛。"

        append_audit(audit_path, {"ts": datetime.now().isoformat(), "status": "OK" if code == 0 else "NONZERO", "route": route, "exit_code": code, "cmd": redact_secrets(raw_cmd)})
        result = {
            "ok": code == 0,
            "route": route,
            "exit_code": code,
            "stdout": stdout[:16000],
            "stderr": stderr[:4000],
            "truncated": len(stdout) > 16000,
            "used_calls": used_now,
            "remaining_calls": remaining,
        }
        if budget_notice:
            result["budget_notice"] = budget_notice
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except Exception as exc:
        append_audit(audit_path, {"ts": datetime.now().isoformat(), "status": "ERROR", "route": route, "cmd": redact_secrets(raw_cmd), "error": str(exc)})
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main()
