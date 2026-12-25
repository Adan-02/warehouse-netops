"""Manage the local warehouse simulation."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
import webbrowser

if __name__ == "__main__":
    sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
WORK_DIR = ROOT.parent / "tmp" / ROOT.name
REPORTS = WORK_DIR / "evidence/local"
SERVER = ROOT / "server"
sys.path.insert(0, str(SERVER))
from simulation import SCENE, VERSION, Simulation, SimulationError

BOOT_ID = uuid.uuid4().hex
NETWORKS = {"dashboard": ("default",), "broker": ("default", "iot"), "simulator": ("iot",)}
MOUNTED_INPUTS = {"broker": ("server/broker/start.sh", "server/broker/acl"),
                  "dashboard": ("server/config.example.json",), "simulator": ("tools/publish_sensor.py",)}


def local():
    return Simulation(SERVER, os.environ)


def input_digests(root=ROOT):
    """Only public bind-mounted sources. Compose otherwise sees path changes alone."""
    revisions = {}
    for role, paths in MOUNTED_INPUTS.items():
        digest = hashlib.sha256()
        for path in paths:
            digest.update(hashlib.sha256((root / path).read_bytes()).digest())
        revisions[role] = digest.hexdigest()
    return revisions


def compose_arguments(*arguments, instance=None):
    sim = instance or local()
    sim.settings()
    return ["docker", "compose", "--project-name", sim.project, "--env-file", str(sim.path),
            "-f", str(SERVER / "compose.yaml"), "-f", str(SERVER / "compose.simulation.yaml"), *arguments]


def docker_env(sim):
    # Do not let shell exports or a nearby .env override this instance.
    user = f"{os.getuid()}:{os.getgid()}" if sys.platform == "linux" else "10001:10001"
    revisions = {"SIM_INPUT_" + role.upper(): value for role, value in input_digests().items()}
    return dict(os.environ, **sim.fixed, **revisions, COMPOSE_DISABLE_ENV_FILE="1", SIM_USER=user,
                COMPOSE_PROGRESS=os.environ.get("COMPOSE_PROGRESS", "quiet"),
                SOURCE_SHA256=sim.source_digest(), GIT_COMMIT="worktree")


def compose(*arguments, capture=False, instance=None, stdin=None, timeout=None):
    sim = instance or local()
    return subprocess.run(compose_arguments(*arguments, instance=sim), cwd=SERVER, check=True,
                          text=True, encoding="utf-8", capture_output=capture, input=stdin, env=docker_env(sim), timeout=timeout)


def docker_query(*args):
    return subprocess.run(["docker", *args], text=True, capture_output=True, encoding="utf-8",
                          check=True, timeout=15).stdout.strip()


def pin_local_engine():
    # Pin the verified engine in this CLI process and its children. A context
    # switch in another terminal must never redirect a later up or down.
    endpoint = os.environ.get("DOCKER_HOST")
    if not endpoint or os.environ.get("DOCKER_CONTEXT"):
        endpoint = docker_query("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if not endpoint.startswith(("unix:///", "npipe:////./pipe/")):
        raise SimulationError("请切回本地 Docker 上下文。")
    os.environ.pop("DOCKER_CONTEXT", None)
    os.environ["DOCKER_HOST"] = endpoint


def check_networks(project, token, members, running):
    required = {project+"_default": "false", project+"_iot": "true"}
    names = docker_query("network", "ls", "--filter", "name=^"+project+"_(default|iot)$",
                         "--format", "{{.Name}}").splitlines()
    if running and set(names) != set(required):
        raise SimulationError("模拟网络未完整创建，请先执行 python tools/lab.py simulate。")
    if not names:
        return
    # A project label filter alone cannot detect another project's endpoint.
    fields = ('{{.Name}} {{index .Labels "io.warehouse.instance"}} {{index .Labels "io.warehouse.scene"}} '
              '{{.Driver}} {{.Internal}} {{range $id, $endpoint := .Containers}}{{$id}} {{end}}')
    rows = docker_query("network", "inspect", "--format", fields, *names).splitlines()
    if len(rows) != len(names):
        raise SimulationError("未取得完整的模拟网络信息。")
    for row in rows:
        parts = row.split()
        name = parts[0]
        if name not in required or parts[1:5] != [token, SCENE, "bridge", required[name]]:
            raise SimulationError("网络身份、类型或隔离设置与本机模拟不符。")
        del required[name]
        if set(parts[5:]) != members.get(name, set()):
            raise SimulationError("网络端点与本项目运行中的容器不符，请检查是否有外部接入。")


def check_ownership(sim, *, running=False, idle=False, upgrading=False, allow_batch=False):
    token = sim.settings()["WAREHOUSE_INSTANCE"]
    pin_local_engine()
    project = sim.project
    labels = '{{.Label "io.warehouse.instance"}} {{.Label "io.warehouse.scene"}}'
    fields = (labels+' {{.Label "com.docker.compose.service"}} {{.State}} '
              '{{.Label "com.docker.compose.oneoff"}} {{.ID}} {{.Networks}}|{{.Label "io.warehouse.inputs"}}|{{.Ports}}')
    containers = docker_query("ps", "-a", "--no-trunc", "--filter",
                              "label=com.docker.compose.project="+project, "--format", fields)
    bindings = {"dashboard": {"127.0.0.1:"+sim.fixed["HTTP_BIND_PORT"]+"->8080/tcp"},
                "broker": {"127.0.0.1:"+sim.fixed["MQTT_BIND_PORT"]+"->1883/tcp"}, "simulator": set()}
    services, members = {}, {}
    revisions = input_digests() if running else {}
    for line in containers.splitlines():
        identity, _, details = line.partition("|")
        revision, _, ports = details.partition("|")
        parts = identity.split()
        if (len(parts) not in (6, 7) or parts[:2] != [token, SCENE] or parts[2] not in NETWORKS
                or parts[4].lower() not in ("true", "false")):
            raise SimulationError("项目中有外部容器，已停止操作。")
        role, state, oneoff, container = parts[2:6]
        batch = oneoff.lower() == "true"
        if batch and (not allow_batch or idle or role != "simulator"):
            raise SimulationError("存在临时容器，请等批量发布结束后再操作。")
        key = "batch" if batch else role
        if key in services:
            raise SimulationError("项目中有重复容器，已停止操作。")
        services[key] = state
        if state != "running":
            continue
        if {p.strip() for p in ports.split(",") if "->" in p} != bindings[role]:
            raise SimulationError("容器端口与本机回环地址或实例端口不符。")
        actual = set(parts[6].split(",")) if len(parts) == 7 else set()
        for name in actual:
            members.setdefault(name, set()).add(container)
        if running or upgrading:
            # Only the previous single bridge is an acceptable upgrade source.
            legacy = upgrading and actual == {project+"_default"} and (not running or role == "simulator")
            if not legacy and actual != {f"{project}_{net}" for net in NETWORKS[role]}:
                raise SimulationError(f"{role} 网络接线与模拟拓扑不符，请检查 ps 并重新运行 simulate。")
        if running and not (upgrading and role == "simulator") and revision != revisions[role]:
            raise SimulationError(f"{role} 挂载的程序或配置已变化，请重新运行 simulate。")
    volumes = docker_query("volume", "ls", "--filter", "name=^"+project+"_(broker|dashboard)_data$",
                           "--format", "{{.Name}} "+labels)
    for line in volumes.splitlines():
        if line.split()[1:] != [token, SCENE]:
            raise SimulationError("目标数据卷没有相同的模拟身份。")
    check_networks(project, token, members, running)
    if running and (any(services.get(x) != "running" for x in ("broker", "dashboard"))
                    or len(volumes.splitlines()) != 2):
        raise SimulationError("独立模拟服务未完整运行，请先执行 python tools/lab.py simulate。")
    if (idle or "batch" in services) and services.get("simulator") not in (None, "exited", "created"):
        raise SimulationError("持续发布器正在运行。请先用 python tools/lab.py pause 暂停，避免两个启动会话冲突。")
    return services


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise SimulationError("看板地址发生重定向，停止操作。")


def read_api(base_url, path):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(base_url.rstrip("/") + path, timeout=5) as response:
        return json.load(response)


def status(base_url):
    return read_api(base_url, "/api/status")


def require_target(instance=None, url=None, *, idle=True, upgrading=False, allow_batch=False):
    sim = instance or local()
    if url is not None and url.rstrip("/") != sim.url:
        raise SimulationError("指定的 URL 与本机模拟项目地址不符。")
    check_ownership(sim, running=True, idle=idle, upgrading=upgrading, allow_batch=allow_batch)
    row = status(sim.url)
    sim.verify(row)
    version = read_api(sim.url, "/api/version")
    if (not isinstance(version, dict) or version.get("version") != VERSION
            or version.get("source_sha256") != sim.source_digest() or version.get("schema_version") != 3):
        raise SimulationError("看板版本与当前模拟源码不符，请重新运行 simulate。")
    return row


def stream_published(sim, first, latest):
    """Do not credit the stream for a different client using the same device ID."""
    logs = compose("logs", "--tail", "8", "--no-color", "--no-log-prefix", "simulator",
                   capture=True, instance=sim, timeout=10).stdout
    prefix = "SIMULATED PUBACK accepted "
    sent = [json.loads(line[len(prefix):]) for line in logs.splitlines() if line.startswith(prefix)]
    fields = ("device_id", "boot_id", "seq", "temperature_c", "humidity_pct")
    return all({field: row[field] for field in fields} in sent for row in (first, latest))


def wait_for_stream(sim, timeout=40):
    """A running process alone does not establish that its samples are being stored."""
    row = require_target(sim, idle=False)
    deadline = time.monotonic() + timeout
    first = None
    while time.monotonic() < deadline:
        sim.verify(row)
        if (row.get("data_status") == "online" and row.get("broker_connected") is True
                and row.get("storage_state") == "healthy" and row.get("boot_id")
                and row.get("humidity_pct") is not None and row.get("last_seen_at")):
            if (first and first["boot_id"] == row["boot_id"] and row["seq"] > first["seq"]
                    and row["last_seen_at"] > first["last_seen_at"]):
                if check_ownership(sim, running=True).get("simulator") != "running":
                    raise SimulationError("已收到消息，但持续发布器未运行，请检查 ps。")
                if not stream_published(sim, first, row):
                    raise SimulationError("收到的读数与持续发布器不符，请检查是否有其他客户端在发布。")
                print(f"模拟采集正常，序号 {first['seq']} → {row['seq']}，"
                      f"{row['temperature_c']:.2f} °C，{row['humidity_pct']:.2f} %RH。")
                return
            first = row
        time.sleep(1)
        row = status(sim.url)
    raise SimulationError("未看到同一次启动的连续模拟读数。请先查看 ps 和 status。")


def show_topology(sim):
    services = check_ownership(sim, running=True, allow_batch=True)
    print(f"{sim.project} · 本机 Docker 网络接线")
    roles = dict(NETWORKS)
    if "batch" in services:
        roles["batch"] = NETWORKS["simulator"]
    for role, nets in roles.items():
        state = services.get(role, "未创建")
        wiring = " + ".join(nets) if state == "running" else "未核验接线"
        print(f"  {role:<10} {state:<10} {wiring}")
    print(f"本机看板 {sim.url}，MQTT 127.0.0.1:{sim.fixed['MQTT_BIND_PORT']}。")
    print("iot 为内部网络，消息服务连接两侧。")


def publish_demo(seq: int, temperature: float, humidity: float | None = None) -> None:
    require_target()
    reading = {"device_id": "cabinet-01", "boot_id": BOOT_ID, "seq": seq, "temperature_c": temperature}
    if humidity is not None:
        reading["humidity_pct"] = humidity
    payload = json.dumps(reading, separators=(",", ":"))
    # The broker reads its own credential environment. Passwords never enter command output.
    command = (
        'exec mosquitto_pub -h 127.0.0.1 -p 1883 -u cabinet-01 '
        '-P "$MQTT_DEVICE_PASSWORD" -t warehouse/cabinet-01/telemetry '
        '-q 1 -V mqttv5 -m "$1"'
    )
    compose("exec", "-T", "broker", "sh", "-c", command, "demo", payload, capture=True)


def main():
    parser = argparse.ArgumentParser(description="仓库网络运维实验 · 独立本机模拟")
    sub = parser.add_subparsers(dest="action", required=True)
    initialize = sub.add_parser("init", help="仅初始化本机模拟配置")
    initialize.add_argument("--bind-ip", default="127.0.0.1")
    initialize.add_argument("--demo", action="store_true", required=True)
    start = sub.add_parser("simulate", help="一键启动看板、消息服务和每五秒一次的模拟采集")
    start.add_argument("--open", action="store_true", help="验证连续读数后在浏览器打开看板")
    sub.add_parser("up", help="构建并启动消息服务与看板，供独立验收")
    sub.add_parser("pause", help="只暂停持续模拟采集，保留看板和历史")
    sub.add_parser("resume", help="恢复持续模拟采集")
    sub.add_parser("down", help="停止本机模拟项目，保留历史卷")
    sub.add_parser("ps", help="查看模拟容器")
    sub.add_parser("topology", help="只读核对模拟网络隔离和容器接线")
    sub.add_parser("verify", help="用临时项目验证隔离、采集和故障恢复，结束后清理临时服务")
    check = sub.add_parser("status", help="读取模拟服务状态")
    check.add_argument("--url")
    demo = sub.add_parser("demo", help="向暂停持续采集的本机模拟服务发送有限组读数")
    demo.add_argument("--count", type=int, default=12)
    demo.add_argument("--interval", type=float, default=5)
    demo.add_argument("--scenario", choices=("normal", "high-temperature", "high-humidity", "recovery"),
                      default="normal", help="选择正常、高温、高湿或恢复读数")
    args = parser.parse_args()
    if args.action == "verify":
        return verify()
    sim = local()
    if args.action == "topology":
        show_topology(sim)
        return
    if args.action == "init":
        if args.bind_ip != "127.0.0.1":
            parser.error("本机模拟只允许 127.0.0.1。")
        sim.initialize()
        print(f"已准备 {sim.project}，看板地址 {sim.url}。")
        return
    if args.action == "status":
        print(json.dumps(require_target(sim, args.url, idle=False, allow_batch=True), ensure_ascii=False, indent=2))
        return
    if args.action == "ps":
        check_ownership(sim, allow_batch=True)
        compose("--profile", "stream", "ps", "--all")
        return
    if args.action == "simulate":
        sim.initialize()
    if args.action == "demo" and (args.count < 1 or args.interval < 0 or not math.isfinite(args.interval)):
        parser.error("count 必须为正整数，interval 必须是有限非负数")
    with sim.control():
        run_action(sim, args)
    if args.action == "simulate" and args.open:
        webbrowser.open(sim.url)


def start_services(sim, *, streaming=False):
    check_ownership(sim, idle=not streaming, upgrading=True)
    print(f"正在构建并检查本机模拟 {sim.project}，看板 {sim.url}", flush=True)
    compose("up", "-d", "--build", "--wait", "--wait-timeout", "120", "broker", "dashboard", instance=sim)
    require_target(sim, idle=not streaming, upgrading=streaming)


def wait_for_probe_exit(sim):
    # compose run can time out after creating the 60 s --rm probe but before
    # returning its full ID. Never guess a container ID to stop in that case.
    deadline = time.monotonic() + 65
    while "batch" in check_ownership(sim, allow_batch=True):
        if time.monotonic() >= deadline:
            raise SimulationError(f"临时探针未退出，已保留 {sim.project} 现场。")
        time.sleep(1)


def verify():
    """Own an entirely new project; never stop or reuse the user's simulator."""
    project = "warehouse-sim-check-" + uuid.uuid4().hex[:12]
    with socket.socket() as http, socket.socket() as mqtt:
        http.bind(("127.0.0.1", 0))
        mqtt.bind(("127.0.0.1", 0))
        overrides = dict(WAREHOUSE_COMPOSE_PROJECT=project,
                         HTTP_BIND_PORT=str(http.getsockname()[1]), MQTT_BIND_PORT=str(mqtt.getsockname()[1]))
    sim = Simulation(SERVER, dict(os.environ, **overrides))
    if sim.path.parent.exists():
        raise SimulationError("临时项目名已占用，未使用已有目录。")
    sim.initialize()
    original = sim.settings()
    tag = sim.fixed["DASHBOARD_IMAGE"]
    started = False
    try:
        with sim.control():
            if check_ownership(sim) or docker_query("image", "ls", "-q", tag):
                raise SimulationError("临时项目已有同名容器或镜像，未操作这些资源。")
            started = True
            start_services(sim)
        return subprocess.run([sys.executable, "-B", str(ROOT / "tools/check_integration.py")],
                              cwd=ROOT, env=dict(os.environ, **overrides)).returncode
    finally:
        # Recheck ownership after the child releases its lock, even on failure.
        with sim.control():
            if sim.settings() != original:
                raise SimulationError("临时项目身份已变化，保留现场。")
            if started:
                wait_for_probe_exit(sim)
                if sim.settings() != original:
                    raise SimulationError("临时项目身份已变化，保留现场。")
                check_ownership(sim, idle=True)
                compose("--profile", "stream", "down", "--volumes", instance=sim)
                if docker_query("image", "ls", "-q", tag):
                    docker_query("image", "rm", "--no-prune", tag)
        directory = sim.path.parent
        (directory / "observations").rmdir()
        for name in ("control.lock", "device.env", ".env"):
            (directory / name).unlink()
        directory.rmdir()
        print("本次临时实例已清理。")


def run_action(sim, args):
    if args.action in ("up", "simulate"):
        start_services(sim, streaming=args.action == "simulate")
    if args.action in ("simulate", "resume"):
        if args.action == "resume":
            require_target(sim, idle=False)
        print("等待持续采集器同一会话的两条读数入库…", flush=True)
        compose("up", "-d", "--no-deps", "--no-build", "simulator")
        wait_for_stream(sim)
    elif args.action == "pause":
        services = check_ownership(sim)
        if "simulator" in services:
            compose("stop", "simulator")
        print("持续采集已暂停，20 秒无新数据后看板显示“采样过期”。")
    elif args.action == "down":
        check_ownership(sim)
        compose("--profile", "stream", "down")
        print(f"已停止 {sim.project}，历史卷和凭据保留。")
    elif args.action == "demo":
        require_target(sim)
        compose("run", "--rm", "--no-deps", "-T", "simulator", "--count", str(args.count),
                "--interval", str(args.interval), "--scenario", args.scenario)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("已取消本次命令。用 ps 检查后台模拟服务。")
        sys.exit(130)
    except SimulationError as error:
        print(f"未执行或已停止操作。{error}", file=sys.stderr)
        sys.exit(1)
    except (subprocess.SubprocessError, OSError, ValueError) as error:
        print(f"实验命令失败，请检查 Docker 和模拟服务日志。{type(error).__name__}", file=sys.stderr)
        sys.exit(1)
