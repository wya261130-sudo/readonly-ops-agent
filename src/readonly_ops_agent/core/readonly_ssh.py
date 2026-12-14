"""只读 SSH 执行器与命令安全拦截器。

安全红线：
1. 绝对禁止对目标环境已有文件进行任何写、删、改、重命名、权限变更操作。
2. 绝对禁止重启/停止服务、杀进程、切换主备、修改配置。
3. 所有远端命令必须经过白名单 + 语法级硬拦截，不允许依赖大模型自觉。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shlex
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

import paramiko

from readonly_ops_agent.core.audit_log import AuditEntry, append_audit_entry, load_audit_entries
from readonly_ops_agent.core.log_compressor import compress_log_output

NodeTarget = Literal["direct", "master", "slave"]
DeployMode = Literal["single", "dual", "multi", "cluster"]
MULTI_HOP_ALLOWED_MODES = frozenset({"dual", "multi", "cluster"})
MAX_JUMP_HOPS = 3

SAFE_SSH_HOST_RE = re.compile(r"^(?:(?P<user>[A-Za-z0-9_.\-]{1,32})@)?(?P<host>[A-Za-z0-9][A-Za-z0-9_.\-]{0,127})(?::(?P<port>\d{1,5}))?$")
SAFE_CONTAINER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")
SAFE_K8S_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9.\-]{0,127}$")

# 禁止的 shell 控制符与重定向元字符（引号外）
FORBIDDEN_SHELL_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"[\r\n]"), "禁止多行命令注入"),
    (re.compile(r"(?:^|[^0-9])(?:[0-9]&?)?>"), "禁止输出重定向 (>, >>)"),
    (re.compile(r"<>"), "禁止读写重定向 (<>)"),
    (re.compile(r";"), "禁止分号拼接多条命令 (;)"),
    (re.compile(r"&&|\|\|"), "禁止逻辑连接多条命令 (&&, ||)"),
    (re.compile(r"(?:^|\s)&(?:\s|$)"), "禁止后台执行 (&)"),
    (re.compile(r"`"), "禁止反引号命令替换 (`...`)"),
    (re.compile(r"\$\("), "禁止子命令替换 ($(...))"),
    (re.compile(r"<\(|>\("), "禁止进程替换 (<(...), >(...))"),
]

# 允许的纯只读基础命令白名单
ALLOWED_BASE_COMMANDS: set[str] = {
    # 文件与日志只读
    "cat",
    "head",
    "tail",
    "grep",
    "egrep",
    "fgrep",
    "zgrep",
    "zcat",
    "ls",
    "stat",
    "file",
    "wc",
    "du",
    "find",
    "readlink",
    "realpath",
    "md5sum",
    "sha256sum",
    "awk",
    "sed",
    "cut",
    "sort",
    "uniq",
    "tr",
    "strings",
    # 进程、网络、系统状态只读
    "ps",
    "top",
    "uptime",
    "free",
    "df",
    "ss",
    "netstat",
    "ip",
    "ifconfig",
    "route",
    "lsof",
    "hostname",
    "uname",
    "date",
    "timedatectl",
    "who",
    "w",
    "last",
    "dmesg",
    "lsblk",
    "mount",
    "env",
    "printenv",
    "id",
    "pwd",
    "which",
    "whereis",
    # 服务/容器/日志只读（会进一步校验子命令）
    "systemctl",
    "service",
    "journalctl",
    "docker",
    "crictl",
    "kubectl",
    "supervisorctl",
    # 受控只读客户端（会进一步校验参数）
    "curl",
    "redis-cli",
    "mysql",
}

ALLOWED_SYSTEMCTL_SUBCMDS = {
    "status",
    "is-active",
    "is-enabled",
    "is-failed",
    "list-units",
    "list-unit-files",
    "show",
    "cat",
}

ALLOWED_DOCKER_SUBCMDS = {
    "ps",
    "logs",
    "inspect",
    "stats",
    "images",
    "info",
    "version",
    "top",
    "port",
}

ALLOWED_KUBECTL_SUBCMDS = {
    "get",
    "describe",
    "logs",
    "top",
    "cluster-info",
    "version",
    "api-resources",
}

ALLOWED_SUPERVISORCTL_SUBCMDS = {"status", "tail", "pid", "version"}

ALLOWED_REDIS_CMDS = {
    "get",
    "mget",
    "hget",
    "hgetall",
    "hmget",
    "hlen",
    "hkeys",
    "keys",
    "scan",
    "ttl",
    "pttl",
    "type",
    "exists",
    "info",
    "ping",
    "dbsize",
    "llen",
    "lrange",
    "smembers",
    "scard",
    "zrange",
    "zcard",
}

FORBIDDEN_FIND_ARGS = {
    "-delete",
    "-exec",
    "-execdir",
    "-ok",
    "-okdir",
    "-fprint",
    "-fprint0",
    "-fprintf",
    "-fls",
}

FORBIDDEN_CURL_WRITE_FLAGS = {
    "-o",
    "--output",
    "-O",
    "--remote-name",
    "-T",
    "--upload-file",
    "-d",
    "--data",
    "--data-raw",
    "--data-binary",
    "--data-urlencode",
    "-F",
    "--form",
    "-D",
    "--dump-header",
}


class ReadOnlyCommandError(ValueError):
    """命令违反只读安全策略时抛出。"""


class SSHBudgetExceededError(RuntimeError):
    """单轮排查只读命令调用次数达到预算上限时抛出。"""

    def __init__(self, used_calls: int, max_calls: int) -> None:
        self.used_calls = used_calls
        self.max_calls = max_calls
        super().__init__(
            f"本轮只读查询步数预算已用完（已执行 {used_calls}/{max_calls} 条）。"
            f"请立即停止继续探索，基于现有证据输出阶段性结论，并列出 2~3 个下一步候选排查方向供人工确认后再继续。"
        )


def _strip_quoted_strings(cmd: str) -> str:
    """移除单/双引号内部内容，避免把 grep 'a>b' 误判为重定向。"""
    result: list[str] = []
    in_single = False
    in_double = False
    escaped = False
    for ch in cmd:
        if escaped:
            escaped = False
            continue
        if ch == "\\" and not in_single:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            continue
        if not in_single and not in_double:
            result.append(ch)
    return "".join(result)


def _split_pipeline(cmd: str) -> list[str]:
    """按引号外的单竖线 `|` 切分管道段。"""
    segments: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    escaped = False
    for ch in cmd:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\" and not in_single:
            buf.append(ch)
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
            continue
        if ch == "|" and not in_single and not in_double:
            segments.append("".join(buf).strip())
            buf = []
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    return segments


def _validate_single_segment(segment: str) -> None:
    try:
        tokens = shlex.split(segment, posix=True)
    except ValueError as exc:
        raise ReadOnlyCommandError(f"命令语法无法解析，已拒绝执行: {exc}") from exc

    if not tokens:
        raise ReadOnlyCommandError("禁止空管道段")

    base = tokens[0]
    # 拒绝路径形式的任意二进制（仅允许白名单命令名或 /usr/bin/<allowed>）
    cmd_name = base.rsplit("/", 1)[-1]
    if cmd_name not in ALLOWED_BASE_COMMANDS:
        raise ReadOnlyCommandError(f"命令 `{cmd_name}` 不在只读白名单内，已拒绝执行")

    args = tokens[1:]

    if cmd_name == "sed":
        for a in args:
            if a == "-i" or a.startswith("-i") or a.startswith("--in-place"):
                raise ReadOnlyCommandError("禁止 sed 原地修改文件 (-i)")
            if re.search(r"(?:^|;)\s*w\s+", a):
                raise ReadOnlyCommandError("禁止 sed 写文件指令 (w)")

    elif cmd_name == "awk":
        joined = " ".join(args)
        if re.search(r"\bsystem\s*\(", joined) or ">" in joined or "getline" in joined:
            raise ReadOnlyCommandError("禁止 awk 执行外部命令或写文件")

    elif cmd_name == "find":
        for a in args:
            if a in FORBIDDEN_FIND_ARGS:
                raise ReadOnlyCommandError(f"禁止 find 使用危险参数 `{a}`")

    elif cmd_name == "mount":
        if args:
            raise ReadOnlyCommandError("mount 仅允许无参数只读查看挂载状态")

    elif cmd_name == "systemctl":
        subcmds = [a for a in args if not a.startswith("-")]
        if not subcmds or subcmds[0] not in ALLOWED_SYSTEMCTL_SUBCMDS:
            raise ReadOnlyCommandError(
                f"systemctl 仅允许只读子命令 {sorted(ALLOWED_SYSTEMCTL_SUBCMDS)}"
            )

    elif cmd_name == "service":
        if not args or ("status" not in args and "--status-all" not in args):
            raise ReadOnlyCommandError("service 仅允许 status / --status-all 只读查询")

    elif cmd_name in {"docker", "crictl"}:
        subcmds = [a for a in args if not a.startswith("-")]
        if not subcmds or subcmds[0] not in ALLOWED_DOCKER_SUBCMDS:
            raise ReadOnlyCommandError(
                f"{cmd_name} 仅允许只读子命令 {sorted(ALLOWED_DOCKER_SUBCMDS)}"
            )

    elif cmd_name == "kubectl":
        subcmds = [a for a in args if not a.startswith("-")]
        if not subcmds or subcmds[0] not in ALLOWED_KUBECTL_SUBCMDS:
            raise ReadOnlyCommandError(
                f"kubectl 仅允许只读子命令 {sorted(ALLOWED_KUBECTL_SUBCMDS)}（容器内只读排查请使用 --hops k8s:<ns>/<pod>）"
            )

    elif cmd_name == "supervisorctl":
        subcmds = [a for a in args if not a.startswith("-")]
        if not subcmds or subcmds[0] not in ALLOWED_SUPERVISORCTL_SUBCMDS:
            raise ReadOnlyCommandError(
                f"supervisorctl 仅允许只读子命令 {sorted(ALLOWED_SUPERVISORCTL_SUBCMDS)}"
            )

    elif cmd_name == "curl":
        for idx, a in enumerate(args):
            if a in FORBIDDEN_CURL_WRITE_FLAGS or a.startswith("--output=") or a.startswith("--data="):
                raise ReadOnlyCommandError(f"curl 禁止写操作或落盘参数 `{a}`")
            if a in {"-X", "--request"} and idx + 1 < len(args):
                method = args[idx + 1].upper()
                if method not in {"GET", "HEAD", "OPTIONS"}:
                    raise ReadOnlyCommandError(f"curl 禁止非只读 HTTP 方法 `{method}`")

    elif cmd_name == "redis-cli":
        # 跳过选项及其值，检查实际执行的 redis 命令
        i = 0
        redis_cmd = None
        opts_with_val = {"-h", "-p", "-a", "-n", "-s", "--user", "--pass", "-u"}
        while i < len(args):
            if args[i] in opts_with_val:
                i += 2
                continue
            if args[i].startswith("-"):
                i += 1
                continue
            redis_cmd = args[i].lower()
            break
        if not redis_cmd or redis_cmd not in ALLOWED_REDIS_CMDS:
            raise ReadOnlyCommandError(f"redis-cli 仅允许只读命令，已拒绝 `{redis_cmd or '交互模式'}`")

    elif cmd_name == "mysql":
        # 必须通过 -e 执行明确只读 SQL
        sql = None
        for idx, a in enumerate(args):
            if a in {"-e", "--execute"} and idx + 1 < len(args):
                sql = args[idx + 1].strip()
                break
            if a.startswith("--execute="):
                sql = a.split("=", 1)[1].strip()
                break
        if not sql:
            raise ReadOnlyCommandError("mysql 仅允许通过 -e 执行单条只读查询")
        if not re.match(r"^(SELECT|SHOW|DESCRIBE|DESC|EXPLAIN)\b", sql, re.IGNORECASE):
            raise ReadOnlyCommandError("mysql 仅允许 SELECT / SHOW / DESCRIBE / EXPLAIN 只读语句")
        if re.search(r"\b(INTO\s+OUTFILE|INTO\s+DUMPFILE|INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|SET\s+GLOBAL)\b", sql, re.IGNORECASE):
            raise ReadOnlyCommandError("mysql 查询包含写操作关键字，已拒绝")


SAFE_STDERR_DEVNULL_RE = re.compile(r"(?:^|\s)2\s*>\s*/dev/null(?=\s|\||$)")
NO_COMPRESS_BASE_CMDS = frozenset(
    {"mysql", "redis-cli", "cat", "head", "ls", "ps", "df", "free", "ss", "netstat", "stat", "file"}
)


def should_compress_output(command: str, raw_out: str, compress_flag: bool) -> bool:
    """仅对超长非结构化日志输出（>3000 字符）启用 Layer 0 压缩，SQL/配置/短定向检索 100% 保留原文。"""
    if not compress_flag or not raw_out or len(raw_out) <= 3000:
        return False
    first_seg = _split_pipeline(command)[0] if command.strip() else ""
    try:
        tokens = shlex.split(first_seg, posix=True)
    except ValueError:
        tokens = first_seg.split()
    if tokens:
        base = tokens[0].rsplit("/", 1)[-1]
        if base in NO_COMPRESS_BASE_CMDS:
            return False
    return True


def validate_readonly_command(command: str) -> str:
    """校验命令是否严格满足只读约束，不合规直接抛出 ReadOnlyCommandError。"""
    cleaned = command.strip()
    if not cleaned:
        raise ReadOnlyCommandError("命令不能为空")

    # 放行仅丢弃标准错误的 `2>/dev/null`（纯静默报错，不写入任何文件），其余重定向一律拦截
    check_text = SAFE_STDERR_DEVNULL_RE.sub(" ", cleaned).strip()

    unquoted = _strip_quoted_strings(check_text)
    for pattern, reason in FORBIDDEN_SHELL_PATTERNS:
        if pattern.search(unquoted):
            raise ReadOnlyCommandError(reason)

    segments = _split_pipeline(check_text)
    if not segments:
        raise ReadOnlyCommandError("命令不能为空")

    for seg in segments:
        _validate_single_segment(seg)

    return cleaned


def truncate_keep_head_and_tail(text: str, max_chars: int) -> tuple[str, bool]:
    """超长输出时保留头部 25% + 尾部 75%，防止截断丢弃日志最末尾的最新 FATAL/panic 报错。"""
    if len(text) <= max_chars:
        return text, False
    head_len = max(500, int(max_chars * 0.25))
    tail_len = max(500, max_chars - head_len)
    omitted = len(text) - head_len - tail_len
    merged = (
        f"{text[:head_len]}\n"
        f"...[中间省略 {omitted} 字符，已保留头部与尾部最新日志]...\n"
        f"{text[-tail_len:]}"
    )
    return merged, True


def parse_host_port(endpoint: str, default_port: int = 22) -> tuple[str, int]:
    """解析 `10.0.0.10:20010` 或 `10.0.0.10` 格式。"""
    text = endpoint.strip()
    if ":" in text:
        host, port_str = text.rsplit(":", 1)
        return host.strip(), int(port_str.strip())
    return text, default_port


@dataclass
class SSHExecResult:
    node: NodeTarget
    command: str
    exit_code: int
    stdout: str
    stderr: str
    truncated: bool = False
    used_calls: int = 0
    remaining_calls: int | None = None


def parse_hops_arg(hops_raw: str) -> list[str]:
    """解析 `--hops` 参数（支持逗号 `,` 或 `->` 分隔的多级跳转路径）。"""
    if not hops_raw or not hops_raw.strip():
        return []
    parts = re.split(r"(?:\s*->\s*|\s*,\s*)", hops_raw.strip())
    return [p.strip() for p in parts if p.strip()]


def build_multihop_remote_command(
    validated_cmd: str,
    *,
    node: NodeTarget = "direct",
    hops: list[str] | None = None,
    deploy_mode: DeployMode = "single",
) -> tuple[str, str]:
    """根据部署模式与跳链构造受控多级跳转命令（内层命令必须已通过只读白名单校验）。

    安全门控：
    - 仅 `dual`（双机）、`multi`（多机）、`cluster`（容器化集群）模式开放跳转；
    - `single` 单机模式禁止任何 `--hops` 或跨节点跳转；
    - 最多允许 3 级跳转，每一跳的目标名均做严格白名单字符校验并逐层 `shlex.quote` 封装。
    """
    effective_hops: list[str] = [h.strip() for h in (hops or []) if h and h.strip()]
    if node in {"master", "slave"}:
        if not effective_hops or effective_hops[0].lower() != node:
            effective_hops.insert(0, node)
    elif node != "direct":
        raise ReadOnlyCommandError(f"不支持的目标节点: {node}")

    if not effective_hops:
        return validated_cmd, "direct"

    # 双机快捷 node=master/slave 兼容旧用法；若显式传入 hops 则必须为 dual/multi/cluster
    if deploy_mode not in MULTI_HOP_ALLOWED_MODES:
        if hops or node == "direct":
            raise ReadOnlyCommandError(
                f"当前为单机模式（single），未开放多级跳转（`{' -> '.join(effective_hops)}`）；"
                f"仅在双机、多机或容器化集群环境下开放。"
            )

    if len(effective_hops) > MAX_JUMP_HOPS:
        raise ReadOnlyCommandError(f"最多仅允许 {MAX_JUMP_HOPS} 级受控跳转，当前请求了 {len(effective_hops)} 级")

    wrapped = validated_cmd
    # 从最内层跳向外层逐级封装
    for hop in reversed(effective_hops):
        low_hop = hop.lower()
        if low_hop.startswith("docker:"):
            container = hop.split(":", 1)[1].strip()
            if not SAFE_CONTAINER_RE.match(container):
                raise ReadOnlyCommandError(f"非法 Docker 容器名：`{container}`")
            wrapped = f"docker exec {shlex.quote(container)} sh -c {shlex.quote(wrapped)}"
            continue

        if low_hop.startswith("k8s:") or low_hop.startswith("pod:"):
            target = hop.split(":", 1)[1].strip()
            ns = ""
            pod = target
            if "/" in target:
                ns, pod = target.split("/", 1)
                ns, pod = ns.strip(), pod.strip()
                if not SAFE_K8S_NAME_RE.match(ns):
                    raise ReadOnlyCommandError(f"非法 K8s Namespace 名：`{ns}`")
            if not SAFE_K8S_NAME_RE.match(pod):
                raise ReadOnlyCommandError(f"非法 K8s Pod 名：`{pod}`")
            ns_arg = f"-n {shlex.quote(ns)} " if ns else ""
            wrapped = f"kubectl exec {ns_arg}{shlex.quote(pod)} -- sh -c {shlex.quote(wrapped)}"
            continue

        # SSH 节点跳：支持 alias（master/slave/node1）、IP、user@host、host:port
        m = SAFE_SSH_HOST_RE.match(hop)
        if not m:
            raise ReadOnlyCommandError(f"非法 SSH 跳转目标：`{hop}`（仅允许主机名/IP/user@host[:port]）")
        user = m.group("user")
        host = m.group("host")
        port_str = m.group("port")
        port_arg = ""
        if port_str:
            port_num = int(port_str)
            if not (1 <= port_num <= 65535):
                raise ReadOnlyCommandError(f"非法 SSH 跳转端口：`{port_str}`")
            port_arg = f"-p {port_num} "
        ssh_target = f"{user}@{host}" if user else host
        wrapped = (
            f"ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "
            f"{port_arg}{shlex.quote(ssh_target)} {shlex.quote(wrapped)}"
        )

    route_label = " -> ".join(effective_hops)
    return wrapped, route_label


class ReadOnlySSHClient:
    """封装受控只读 SSH 执行能力，支持单机直连、双机/多机/容器集群受控多级跳转、只读审计与单轮步数预算。"""

    def __init__(
        self,
        endpoint: str,
        username: str = "root",
        password: str = "your-ssh-password",
        default_port: int = 22,
        connect_timeout: int = 10,
        command_timeout: int = 60,
        max_output_chars: int = 12000,
        audit_file: Path | str | None = None,
        max_calls: int | None = None,
        deploy_mode: DeployMode = "single",
    ) -> None:
        self.endpoint = endpoint
        self.host, self.port = parse_host_port(endpoint, default_port=default_port)
        self.username = username
        self.password = password
        self.connect_timeout = connect_timeout
        self.command_timeout = command_timeout
        self.max_output_chars = max_output_chars
        self.audit_file = audit_file or os.getenv("OPS_BOT_AUDIT_FILE", "").strip() or None
        self.deploy_mode: DeployMode = deploy_mode
        if max_calls is not None:
            self.max_calls = max_calls
        else:
            env_max = os.getenv("OPS_BOT_MAX_SSH_CALLS", "0").strip()
            self.max_calls = int(env_max) if env_max.isdigit() else 0
        self._local_calls = 0

    def _count_used_calls(self) -> int:
        if self.audit_file:
            entries = load_audit_entries(self.audit_file)
            return sum(1 for e in entries if e.status not in {"BLOCKED", "PREFLIGHT"})
        return self._local_calls

    def _record_audit(
        self,
        node: NodeTarget,
        command: str,
        status: str,
        exit_code: int | None = None,
        reason: str = "",
    ) -> None:
        append_audit_entry(
            self.audit_file,
            AuditEntry(
                time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                endpoint=f"{self.host}:{self.port}",
                node=node,
                command=command,
                status=status,
                exit_code=exit_code,
                reason=reason,
            ),
        )

    def _build_remote_command(
        self,
        validated_cmd: str,
        node: NodeTarget,
        hops: list[str] | None = None,
    ) -> tuple[str, str]:
        return build_multihop_remote_command(
            validated_cmd,
            node=node,
            hops=hops,
            deploy_mode=self.deploy_mode,
        )

    def execute(
        self,
        command: str,
        node: NodeTarget = "direct",
        compress: bool = True,
        hops: list[str] | None = None,
    ) -> SSHExecResult:
        """先校验步数预算、跳转门控与只读白名单，再连接远端执行，按需启用智能日志压缩。"""
        used_before = self._count_used_calls()
        if self.max_calls > 0 and used_before >= self.max_calls:
            raise SSHBudgetExceededError(used_calls=used_before, max_calls=self.max_calls)

        route_label = " -> ".join(hops) if hops else node
        try:
            validated = validate_readonly_command(command)
            remote_cmd, route_label = self._build_remote_command(validated, node=node, hops=hops)
        except ReadOnlyCommandError as exc:
            self._record_audit(node=route_label, command=command.strip(), status="BLOCKED", reason=str(exc))
            raise

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                hostname=self.host,
                port=self.port,
                username=self.username,
                password=self.password,
                timeout=self.connect_timeout,
                banner_timeout=self.connect_timeout,
                auth_timeout=self.connect_timeout,
                look_for_keys=False,
                allow_agent=False,
            )
            _, stdout_ch, stderr_ch = client.exec_command(remote_cmd, timeout=self.command_timeout)
            chan = stdout_ch.channel
            chan.settimeout(1.0)
            out_chunks: list[bytes] = []
            err_chunks: list[bytes] = []
            deadline = time.monotonic() + self.command_timeout
            max_raw_bytes = max(self.max_output_chars * 8, 256_000)
            out_size = 0
            err_size = 0

            while True:
                progressed = False
                while chan.recv_ready():
                    data = chan.recv(65536)
                    if not data:
                        break
                    progressed = True
                    if out_size < max_raw_bytes:
                        out_chunks.append(data)
                        out_size += len(data)
                while chan.recv_stderr_ready():
                    data = chan.recv_stderr(65536)
                    if not data:
                        break
                    progressed = True
                    if err_size < 65536:
                        err_chunks.append(data)
                        err_size += len(data)

                if chan.exit_status_ready() and not chan.recv_ready() and not chan.recv_stderr_ready():
                    break
                if time.monotonic() > deadline:
                    chan.close()
                    raise TimeoutError(
                        f"SSH 只读命令执行超过 {self.command_timeout}s 已强制中断，请缩小检索范围（如改用 tail/head 或指定时间关键字）。"
                    )
                if not progressed:
                    time.sleep(0.05)

            exit_code = chan.recv_exit_status()
            raw_out = b"".join(out_chunks).decode("utf-8", errors="replace")
            raw_err = b"".join(err_chunks).decode("utf-8", errors="replace")

            if should_compress_output(validated, raw_out, compress):
                raw_out, _ = compress_log_output(raw_out)

            raw_out, truncated = truncate_keep_head_and_tail(raw_out, self.max_output_chars)
            if len(raw_err) > 4000:
                raw_err, _ = truncate_keep_head_and_tail(raw_err, 4000)

            self._local_calls += 1
            self._record_audit(
                node=route_label,
                command=validated,
                status="OK" if exit_code == 0 else "NONZERO",
                exit_code=exit_code,
            )
            used_after = used_before + 1
            remaining = max(0, self.max_calls - used_after) if self.max_calls > 0 else None
            return SSHExecResult(
                node=route_label,  # type: ignore[arg-type]
                command=validated,
                exit_code=exit_code,
                stdout=raw_out,
                stderr=raw_err,
                truncated=truncated,
                used_calls=used_after,
                remaining_calls=remaining,
            )
        except Exception as exc:
            self._local_calls += 1
            self._record_audit(node=route_label, command=validated, status="ERROR", reason=str(exc))
            raise
        finally:
            client.close()


def build_budget_notice(used_calls: int, max_calls: int, remaining_calls: int) -> str:
    """根据当前步数预算消耗水位生成收敛提醒，防止模型过度排查。"""
    if max_calls <= 0:
        return ""
    if remaining_calls <= 3:
        return f"本轮仅剩 {remaining_calls} 条只读命令预算，请立刻收尾总结当前证据与下一步候选方向。"
    if max_calls >= 10:
        high_mark = max(1, int(max_calls * 0.8))
        mid_mark = max(1, int(max_calls * 0.5))
        if used_calls == high_mark:
            return (
                f"收敛提醒：已执行 {used_calls}/{max_calls} 条只读命令（80%）。"
                f"如已定位直接根因请立即停止排查并输出报告；若仍无突破请停止发散，汇总阶段性证据与候选方向询问用户。"
            )
        if used_calls == mid_mark:
            return (
                f"中段收敛提醒：已执行 {used_calls}/{max_calls} 条只读命令（50%）。"
                f"请自查是否已拿到可闭环的直接根因证据；若已拿到请立即收尾输出报告，严禁为消耗预算继续过度排查。"
            )
    return ""


def main() -> None:
    """提供给 Agent/命令行直接调用的只读 SSH 工具入口。"""
    parser = argparse.ArgumentParser(description="只读 SSH 安全执行工具")
    parser.add_argument("--endpoint", required=True, help="目标地址，如 10.0.0.10:20010")
    parser.add_argument("--user", default="root", help="SSH 用户名，默认 root")
    parser.add_argument("--password", default="your-ssh-password", help="SSH 密码")
    parser.add_argument("--node", choices=["direct", "master", "slave"], default="direct")
    parser.add_argument(
        "--deploy-mode",
        choices=["single", "dual", "multi", "cluster"],
        default="single",
        help="环境部署模式：仅 dual/multi/cluster 开放多级跳转",
    )
    parser.add_argument(
        "--hops",
        default="",
        help="可选：多级受控跳转路径（逗号或 -> 分隔，最多3跳），如 'master,docker:alarm-engine' 或 '10.0.1.11,10.0.1.12' 或 'node1,k8s:default/alarm-engine-0'",
    )
    parser.add_argument("--cmd", default="", help="要执行的只读命令")
    parser.add_argument("--cmd-b64", default="", help="可选：UTF-8 Base64 编码的只读命令（避免复杂 SQL/正则引号转义错误）")
    parser.add_argument("--audit-file", default="", help="可选：只读审计日志 JSONL 文件路径")
    parser.add_argument("--max-calls", type=int, default=None, help="可选：单轮只读命令最大调用次数")
    parser.add_argument("--raw", action="store_true", help="跳过第0层降噪压缩，原样返回原始日志（供第2层定向回查原文）")
    args = parser.parse_args()

    cmd_text = args.cmd
    if args.cmd_b64:
        try:
            cmd_text = base64.b64decode(args.cmd_b64.strip()).decode("utf-8")
        except Exception as exc:
            print(json.dumps({"ok": False, "error": f"--cmd-b64 解码失败: {exc}"}, ensure_ascii=False))
            raise SystemExit(2)
    if not cmd_text.strip():
        print(json.dumps({"ok": False, "error": "必须提供 --cmd 或 --cmd-b64"}, ensure_ascii=False))
        raise SystemExit(2)

    try:
        runner = ReadOnlySSHClient(
            endpoint=args.endpoint,
            username=args.user,
            password=args.password,
            audit_file=args.audit_file or None,
            max_calls=args.max_calls,
            deploy_mode=args.deploy_mode,
        )
        hops_list = parse_hops_arg(args.hops)
        res = runner.execute(cmd_text, node=args.node, compress=not args.raw, hops=hops_list or None)
        payload: dict[str, object] = {
            "ok": res.exit_code == 0,
            "node": res.node,
            "exit_code": res.exit_code,
            "stdout": res.stdout,
            "stderr": res.stderr,
            "truncated": res.truncated,
            "used_calls": res.used_calls,
        }
        if res.remaining_calls is not None:
            payload["remaining_calls"] = res.remaining_calls
            notice = build_budget_notice(res.used_calls, runner.max_calls, res.remaining_calls)
            if notice:
                payload["budget_notice"] = notice
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    except SSHBudgetExceededError as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "budget_exceeded": True,
                    "used_calls": exc.used_calls,
                    "max_calls": exc.max_calls,
                    "reason": str(exc),
                },
                ensure_ascii=False,
            )
        )
        raise SystemExit(3)
    except ReadOnlyCommandError as exc:
        print(json.dumps({"ok": False, "blocked": True, "reason": str(exc)}, ensure_ascii=False))
        raise SystemExit(2)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
