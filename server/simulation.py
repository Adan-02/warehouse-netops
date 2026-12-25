"""Local-only Compose identities. Never load server/.env or infer a physical site."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import secrets
import tempfile

SCENE = "local-demo"
VERSION = "local-simulation-1"
DEFAULT_PROJECT = "warehouse-netops-sim"


class SimulationError(ValueError):
    """Explain a rejected operation without echoing credential values."""


def port(value):
    if not re.fullmatch(r"[1-9][0-9]{0,4}", value) or not 1024 <= int(value) <= 65535:
        raise SimulationError("模拟端口需要使用 1024 到 65535 的数字。")
    return value


def write_private(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        path.chmod(0o600)
        stream.write(value)


def device_env(values):
    return "".join(f"{key}={values[key]}\n" for key in
                   ("WAREHOUSE_SCENE", "WAREHOUSE_INSTANCE", "DEMO_MODE", "MQTT_DEVICE_PASSWORD"))


class Simulation:
    def __init__(self, server: Path, environ):
        self.server = server.resolve()
        self.project = environ.get("WAREHOUSE_COMPOSE_PROJECT", DEFAULT_PROJECT)
        if self.project != DEFAULT_PROJECT and not re.fullmatch(r"warehouse-sim-[a-z0-9][a-z0-9-]{0,32}", self.project):
            raise SimulationError("仅可操作独立的本机模拟项目。另建实例请使用 warehouse-sim- 前缀。")
        self.path = self.server / "runtime" / self.project / ".env"
        if self.path.resolve() != self.path:
            raise SimulationError("模拟配置目录不能通过链接指向其他目录。")
        if "WAREHOUSE_ENV_FILE" in environ and Path(environ["WAREHOUSE_ENV_FILE"]).resolve() != self.path:
            raise SimulationError("WAREHOUSE_ENV_FILE 与本模拟项目不符，未读取或修改指定文件。")
        if environ.get("DOCKER_HOST") and not environ["DOCKER_HOST"].startswith(("npipe://", "unix://")):
            raise SimulationError("本机模拟不使用远程 Docker 主机。")
        http = port(environ.get("HTTP_BIND_PORT", "18080"))
        mqtt = port(environ.get("MQTT_BIND_PORT", "11883"))
        if http == mqtt:
            raise SimulationError("HTTP 和 MQTT 端口必须不同。")
        self.url = f"http://127.0.0.1:{http}"
        self.fixed = {
            "WAREHOUSE_SCENE": SCENE, "DEMO_MODE": "true",
            "SERVICE_BIND_IP": "127.0.0.1", "HTTP_BIND_PORT": http, "MQTT_BIND_PORT": mqtt,
            "WAREHOUSE_VOLUME_PREFIX": self.project, "DASHBOARD_IMAGE": self.project+"-dashboard:local",
            "WAREHOUSE_CONFIG_HOST": "./config.example.json",
            "OBSERVATIONS_HOST_DIR": "./runtime/"+self.project+"/observations",
            "SIM_DEVICE_FILE": "./runtime/"+self.project+"/device.env",
            "APP_VERSION": VERSION,
        }
        for key in self.fixed.keys() | {"WAREHOUSE_INSTANCE", "MQTT_VIEWER_PASSWORD", "MQTT_DEVICE_PASSWORD",
                                       "COMPOSE_PROFILES", "COMPOSE_FILE", "COMPOSE_ENV_FILES"}:
            if key in environ and environ[key] != self.fixed.get(key):
                raise SimulationError(f"外部变量 {key} 与隔离配置冲突，请先清除。")

    def initialize(self):
        if self.path.parent.exists():
            self.settings()
            return
        base = self.path.parent.parent
        base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            pending = Path(tmp) / "instance"
            pending.mkdir(mode=0o700)
            (pending / "observations").mkdir(mode=0o700)
            values = dict(self.fixed, WAREHOUSE_INSTANCE=secrets.token_hex(16),
                          MQTT_DEVICE_PASSWORD=secrets.token_hex(24), MQTT_VIEWER_PASSWORD=secrets.token_hex(24))
            write_private(pending / ".env", "".join(f"{k}={v}\n" for k, v in values.items()))
            write_private(pending / "device.env", device_env(values))
            pending.rename(self.path.parent)

    def settings(self):
        directory = self.path.parent
        for path in (self.path, directory / "device.env", directory / "observations"):
            if path.resolve() != path or path.is_symlink():
                raise SimulationError("模拟配置和观测目录必须独立，不能使用链接。")
        if not (directory / "observations").is_dir() or not self.path.is_file():
            raise SimulationError("请先运行 python tools/lab.py simulate 或 init --demo。")
        values = {}
        for line in self.path.read_text(encoding="utf-8").splitlines():
            k, sep, v = line.partition("=")
            if not sep or k in values:
                raise SimulationError("模拟配置格式错误或包含重复项。")
            values[k] = v
        variable = {"WAREHOUSE_INSTANCE":32, "MQTT_DEVICE_PASSWORD":48, "MQTT_VIEWER_PASSWORD":48}
        if (values.keys() != self.fixed.keys() | variable.keys()
                or any(values[k] != v for k, v in self.fixed.items())
                or any(not re.fullmatch("[0-9a-f]{"+str(n)+"}", values[k]) for k, n in variable.items())
                or values["MQTT_DEVICE_PASSWORD"] == values["MQTT_VIEWER_PASSWORD"]
                or not (directory / "device.env").is_file()
                or (directory / "device.env").read_text(encoding="utf-8") != device_env(values)):
            raise SimulationError("模拟身份、端口或凭据不匹配，未覆盖原配置。")
        return values

    @contextmanager
    def control(self):
        """A finite publisher, restart, and integration run must not overlap."""
        self.settings()
        path = self.path.with_name("control.lock")
        if path.is_symlink() or path.resolve() != path:
            raise SimulationError("模拟实例锁路径异常。")
        # The OS releases this lock on close, even if the caller was interrupted.
        with path.open("a+b") as lock:
            try:
                if os.name == "nt":
                    import msvcrt
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise SimulationError("该实例已有操作正在进行，请稍后再试。") from None
            yield

    def verify(self, row):
        if (not isinstance(row, dict) or row.get("scene") != SCENE or row.get("demo_mode") is not True
                or row.get("device_id") != "cabinet-01"
                or row.get("instance_id") != self.settings()["WAREHOUSE_INSTANCE"]):
            raise SimulationError("目标实例或设备不匹配，拒绝向该服务发送模拟数据。")

    def source_digest(self):
        digest = hashlib.sha256()
        for path in sorted((self.server / "app").rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                digest.update(path.relative_to(self.server).as_posix().encode() + b"\0")
                digest.update(hashlib.sha256(path.read_bytes()).digest())
        return digest.hexdigest()
