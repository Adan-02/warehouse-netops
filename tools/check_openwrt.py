"""Run OpenWrt regression tests on temporary QEMU disks."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import lab
from virtualization import runtime

ROUTER = ROOT / "router"
TESTS = ROUTER / "tests/openwrt"
CACHE = lab.WORK_DIR / "cache/openwrt"
EVIDENCE = lab.REPORTS
IMAGE = "warehouse-openwrt-check:local"
FEEDS = {"base": "packages/x86_64/base",
         "kmods": "targets/x86/64/kmods/6.12.112-1-b4125196ecec75391093e1e2edeba490"}
SOURCES = ("lab-router.sh", "warehouse-netops-guard", "virtual-router.sh", "trial/transaction.sh", "trial/boot-recover")
SUITE = ("run.sh", "router.sh", "endpoint.sh", "matrix.sh", "matrix-router.sh", "matrix.awk", "verify.awk", "bench.sh",
         "vpn-prepare.sh", "vpn-packages.sha256")


def checked(path, expected, url=None):
    if not path.exists() and url:
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as tmp:
            new = Path(tmp) / path.name
            runtime.download(url, new, expected)
            if not path.exists():
                new.rename(path)
    if not path.is_file():
        raise ValueError(f"缺少 {path.name}，请先准备文件或使用 --prepare。")
    if runtime.digest(path) != expected:
        raise ValueError(f"{path.name} 与锁定的 SHA-256 不一致，未覆盖原文件。")
    return path.resolve()


def base_image(explicit, prepare):
    images = json.loads((ROOT / "images.lock.json").read_text(encoding="utf-8"))["images"]
    image, = [item for item in images if item["filename"].startswith("openwrt-")]
    if explicit:
        return checked(explicit, image["checksum"])
    cached = CACHE / image["filename"]
    if not cached.exists():
        previous = runtime.load_paths().images / image["filename"]
        if previous.exists():
            return checked(previous, image["checksum"])
    return checked(cached, image["checksum"], image["url"] if prepare else None)


def vpn_packages(prepare, destination, manifest):
    folder = CACHE / "vpn"

    def package(row):
        expected, relative = row.split()
        feed, name = relative.split("/")
        url = f"https://downloads.openwrt.org/releases/25.12.6/{FEEDS[feed]}/{name}"
        verified = checked(folder / relative, expected, url if prepare else None)
        (destination / feed).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(verified, destination / relative)

    rows = manifest.read_text(encoding="ascii").splitlines()
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(package, rows))


def snapshot(destination):
    # A run can take minutes. Keep its guest scripts and verdict code together,
    # and never expose generated router configurations to this container.
    for name in (*SOURCES, *("tests/openwrt/" + p for p in SUITE)):
        source, target = ROUTER / name, destination / name
        if source.resolve() != source:
            raise ValueError(f"不接受链接的测试文件 {name}。")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def ensure_image(prepare):
    if lab.docker_query("image", "ls", "-q", IMAGE):
        return
    if not prepare:
        raise ValueError("缺少本机测试工具镜像，首次运行请加 --prepare。")
    # Both Dockerfiles are self-contained. Never send the project as build context.
    for tag, path in (("warehouse-vm-tools:20261119", ROOT / "virtualization/Dockerfile.tools"),
                      (IMAGE, TESTS / "Dockerfile")):
        if not lab.docker_query("image", "ls", "-q", tag):
            subprocess.run(["docker", "build", "--pull=false", "-t", tag, "-"], input=path.read_bytes(), check=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="一次性 QEMU 分区、隧道与恢复验收")
    parser.add_argument("mode", choices=("matrix", "vpn", "trial", "bench"))
    parser.add_argument("--base", type=Path, help="只读的已锁定 OpenWrt ext4 .img.gz 文件")
    parser.add_argument("--prepare", action="store_true", help="允许联网下载缺少的依赖及构建本机工具镜像，然后断网验收")
    args = parser.parse_args(argv)
    lab.pin_local_engine()
    base = base_image(args.base, args.prepare)
    CACHE.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=CACHE) as work:
        mounts = {"/base.img.gz": base, "/router": Path(work) / "router"}
        snapshot(mounts["/router"])
        if args.mode == "vpn":
            mounts["/vpn"] = Path(work) / "vpn"
            vpn_packages(args.prepare, mounts["/vpn"], mounts["/router"] / "tests/openwrt/vpn-packages.sha256")
        ensure_image(args.prepare)
        return run(args.mode, mounts)


def run(mode, mounts):
    command = ["docker", "run", "--rm", "--pull=never", "--network", "none", "--cap-drop", "NET_RAW",
               "--security-opt", "no-new-privileges", "-e", "WAREHOUSE_DISPOSABLE_CONTAINER=1"]
    for target, source in mounts.items():
        if "," in str(source):
            raise ValueError("Docker 挂载路径不能包含逗号。")
        command += ["--mount", f"type=bind,source={source},target={target},readonly"]
    print(f"OpenWrt · {mode} 正在断网容器中运行，预计需要几分钟。", flush=True)
    base_sha256 = runtime.digest(mounts["/base.img.gz"])
    started = datetime.now(timezone.utc)
    result = subprocess.run([*command, "--entrypoint", "sh", IMAGE, "/router/tests/openwrt/run.sh", mode],
                            capture_output=True, encoding="utf-8", errors="replace")
    lines = result.stdout.splitlines()
    passed = result.returncode == 0 and lines[-1:] == [f"VERIFIED {mode}"]
    if not passed:
        print("\n".join(lines[-30:]), result.stderr[-2000:], file=sys.stderr)
    # Keep verdicts and counters, not console traces, local paths or configuration.
    records = [line for line in lines if line.startswith(("QCHECK ", "PHASE ", "ENDPOINT ", "MEASURE ",
               "CHECK ", "FORWARD ", "DROP ", "WAN-LOSS ", "FORBIDDEN ", "VERIFIED "))]
    folder = mounts["/router"]
    report = dict(started_at=started.isoformat(), completed_at=datetime.now(timezone.utc).isoformat(),
                  scope="offline QEMU", hardware_validated=False, mode=mode, passed=passed,
                  base_sha256=base_sha256,
                  router_files_sha256={p.relative_to(folder).as_posix(): runtime.digest(p)
                                       for p in sorted(folder.rglob("*")) if p.is_file()},
                  records=records)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    path = EVIDENCE / f"openwrt-{mode}-{started:%Y%m%dT%H%M%S%fZ}.json"
    with path.open("x", encoding="utf-8") as out:
        json.dump(report, out, indent=2)
        out.write("\n")
    groups = sum(line.startswith("CHECK ") for line in records)
    count = f"，共 {groups} 组连接检查" if groups else ""
    print(f"{mode} {'通过' if passed else '未通过'}{count}。本机报告保存在 {path}")
    return result.returncode or int(not passed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError, lab.SimulationError) as error:
        sys.exit(f"未完成离线回归。{error}")
