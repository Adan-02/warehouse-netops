"""Probe the lab server TCP ports from a selected network zone."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import errno
import ipaddress
import json
import math
from pathlib import Path
import socket
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from app.network_plan import POLICY, SERVICE_IP, SUBNETS


def client_address(role, value):
    """The offline bench has its own WireGuard and WAN endpoints."""
    ip = ipaddress.IPv4Address(value)
    if role in ("office", "iot"):
        subnet = ipaddress.IPv4Network(SUBNETS[role])
        if subnet.network_address + 1 < ip < subnet.broadcast_address:
            return str(ip)
    elif str(ip) == {"vpn": "10.66.66.2", "wan": "172.31.250.2"}[role]:
        return str(ip)
    raise ValueError("源 IP 与课堂台架的测试分区不符，不能使用网关、网络地址或广播地址")


def main() -> int:
    parser = argparse.ArgumentParser(description="从各分区检查仓库主机的指定 TCP 端口")
    parser.add_argument("--role", choices=POLICY, required=True)
    parser.add_argument("--host", default=SERVICE_IP, choices=[SERVICE_IP])
    parser.add_argument("--source-ip", required=True, help="测试终端当前分区的 IPv4 地址")
    parser.add_argument("--timeout", type=float, default=3)
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args()
    try:
        source = client_address(arguments.role, arguments.source_ip)
    except ValueError as error:
        parser.error(str(error))
    host = arguments.host
    if not math.isfinite(arguments.timeout) or not 0 < arguments.timeout <= 30:
        parser.error("timeout 必须在 0 到 30 秒之间")
    if arguments.output and (arguments.output.exists() or arguments.output.is_symlink()):
        parser.error("验收文件已存在，请指定新路径，保留以前的证据")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as source_check:
            source_check.bind((source, 0))
    except OSError:
        parser.error("测试终端没有这个源 IP，先连接指定分区并核对地址")
    results = []
    for port, expected in POLICY[arguments.role].items():
        start = time.monotonic()
        try:
            with socket.create_connection((host, port), timeout=arguments.timeout, source_address=(source, 0)):
                connected, detail, inconclusive = True, "connected", False
        except OSError as error:
            connected, detail = False, f"{type(error).__name__}: {error}"
            # The template uses DROP, so expect a timeout on denied ports.
            inconclusive = not (isinstance(error, TimeoutError) or error.errno in {errno.ETIMEDOUT, 10060})
        results.append({
            "port": port,
            "expected_connect": expected,
            "connected": connected,
            "matches_expected": connected == expected and not inconclusive,
            "inconclusive": inconclusive,
            "needs_firewall_evidence": not expected,
            "elapsed_ms": round((time.monotonic() - start) * 1000, 1),
            "detail": detail,
        })
    report = {
        "scope": "physical_bench_tcp_only",
        "firewall_verified": False,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "role": arguments.role,
        "source_ip": source,
        "destination": host,
        "results": results,
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if arguments.output:
        arguments.output.parent.mkdir(parents=True, exist_ok=True)
        with arguments.output.open("x", encoding="utf-8") as stream:
            stream.write(rendered + "\n")
    return 0 if all(row["matches_expected"] for row in results) else 1


if __name__ == "__main__":
    sys.exit(main())
