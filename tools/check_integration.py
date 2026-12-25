"""Test MQTT ingestion and recovery by restarting the test broker and dashboard."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from ipaddress import IPv4Address
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

from lab import (REPORTS, SimulationError, check_ownership, compose, docker_query, local, publish_demo,
                 read_api, require_target, status)
from simulation import DEFAULT_PROJECT, VERSION


class CheckFailure(AssertionError):
    """A diagnostic authored here, without raw responses or command arguments."""


def wait_for(base_url, predicate, description, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            row = status(base_url)
            if predicate(row):
                return row
        except (OSError, urllib.error.URLError, json.JSONDecodeError):
            pass
        time.sleep(0.5)
    raise CheckFailure(f"Timed out waiting for {description}")


def wait_for_rejections(url, before, count):
    expected = before["counters"]["rejected"] + count
    after = wait_for(url, lambda row: row["counters"]["rejected"] >= expected,
                     f"{count} rejected readings")
    if after["counters"]["rejected"] != expected:
        raise CheckFailure("Unexpected number of rejected readings")
    if after["counters"]["accepted"] != before["counters"]["accepted"]:
        raise CheckFailure("Accepted count changed while rejecting invalid readings")
    for field in ("seq", "last_seen_at", "temperature_c", "humidity_pct"):
        if after[field] != before[field]:
            raise CheckFailure(f"Invalid reading changed {field}")


def mqtt_publish(role, topic, payload=""):
    # Credentials are expanded inside the broker container, never copied to Python or evidence.
    auth = {
        "device": '-u cabinet-01 -P "$MQTT_DEVICE_PASSWORD"',
        "viewer": '-u warehouse-dashboard -P "$MQTT_VIEWER_PASSWORD"',
        "wrong": '-u cabinet-01 -P deliberately-wrong-integration-password',
        "anonymous": "",
    }[role]
    command = f'exec mosquitto_pub -h 127.0.0.1 -p 1883 -V mqttv5 -d {auth} -t "$1" -q 1 -m "$2"'
    try:
        result = compose("exec", "-T", "broker", "sh", "-c", command,
                         "integration", topic, payload, capture=True)
        return result.returncode, result.stdout + "\n" + result.stderr
    except subprocess.CalledProcessError as error:
        return error.returncode, (error.stdout or "") + "\n" + (error.stderr or "")


def require_denied(role, topic):
    returncode, output = mqtt_publish(role, topic, "blocked-test-message")
    # A rejected QoS 1 publication still exits 0. Only the ordered MQTT 5
    # acknowledgements distinguish it from a failed login or transport error.
    acks = "\n".join(line for line in output.splitlines() if "CONNACK" in line or "PUBACK" in line)
    if role in ("anonymous", "wrong"):
        if returncode != 135 or not re.fullmatch(r"Client \S+ received CONNACK \(135\)", acks):
            raise CheckFailure("Expected MQTT authentication denial at CONNACK (135)")
    else:
        expected = r"Client (\S+) received CONNACK \(0\)\nClient \1 received PUBACK \(Mid: 1, RC:135\)"
        if returncode != 0 or not re.fullmatch(expected, acks):
            raise CheckFailure("Expected successful MQTT login followed by PUBACK denial (135)")


def check_iot(simulation, sequence):
    """Use the publisher's actual network and credential mount, never the viewer."""
    require_target(simulation)
    container = compose("ps", "-q", "dashboard", capture=True).stdout.strip()
    address = '{{(index .NetworkSettings.Networks "' + simulation.project + '_default").IPAddress}}'
    ip = IPv4Address(docker_query("inspect", "--type", "container", "--format", address, container))
    probe = Path(__file__).with_name("iot_check.py").read_text(encoding="utf-8")
    batch = compose("run", "--rm", "--no-deps", "--detach", "--entrypoint", "sleep", "simulator", "60",
                    capture=True, timeout=30).stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{64}", batch):
        raise CheckFailure("Missing full ID for the temporary IoT container")
    try:
        if check_ownership(simulation, running=True, allow_batch=True).get("batch") != "running":
            raise CheckFailure("Temporary IoT container is not running on the verified network")
        result = subprocess.run(["docker", "exec", "-i", batch, "python", "-", str(ip), str(sequence)],
                                input=probe, text=True, encoding="utf-8", capture_output=True, check=True, timeout=35)
    finally:
        # Stop only the exact one-off container returned by this run. Docker
        # may still list it briefly while --rm finishes removing the endpoint.
        docker_query("stop", "--time", "1", batch)
        deadline = time.monotonic() + 5
        while docker_query("ps", "-aq", "--filter", "id=" + batch):
            if time.monotonic() >= deadline:
                raise CheckFailure("Temporary IoT container was not removed")
            time.sleep(0.2)
    # Verify the listener still works from the published loopback port.
    require_target(simulation)
    return json.loads(result.stdout)


def main():
    parser = argparse.ArgumentParser(description="运行仓库网络运维实验包的软件集成验收")
    parser.add_argument("--url", help="必须与独立本机模拟实例地址一致")
    parser.add_argument("--output", type=Path, help=f"新建 JSON 报告，默认目录为 {REPORTS}")
    args = parser.parse_args()
    try:
        simulation = local()
        args.url = args.url or simulation.url
        if args.output is None:
            args.output = REPORTS / f"{simulation.project}-{time.time_ns()}.json"
        if (args.output.suffix.lower() != ".json" or args.output.is_symlink() or args.output.exists()
                or args.output.resolve().is_relative_to(simulation.server / "runtime")):
            raise SimulationError("请选择未占用的 JSON 报告路径，不能写入实例目录或覆盖已有文件。")
        if not __debug__:
            raise SimulationError("验收依赖断言，请关闭 Python 优化模式。")
        if args.url.rstrip("/") != simulation.url:
            raise SimulationError("指定的 URL 与本机模拟项目地址不符。")
        if simulation.project == DEFAULT_PROJECT:
            raise SimulationError("验收会重启服务，禁止使用默认持续模拟项目。请使用独立测试项目或运行 python tools/lab.py verify。")
        with simulation.control():
            require_target(simulation, args.url)
            return run_checks(simulation, args)
    except (SimulationError, OSError, subprocess.SubprocessError, ValueError) as error:
        print(f"拒绝验收。{error if isinstance(error, SimulationError) else type(error).__name__}", file=sys.stderr)
        return 1


def run_checks(simulation, args):
    broker_stopped = False
    checks = []
    started = datetime.now(timezone.utc).isoformat()
    source = simulation.source_digest()
    active_check = "mqtt_subscription"
    sequence_base = time.time_ns() // 1_000_000

    def check(name, callback):
        nonlocal active_check
        active_check = name
        begin = time.monotonic()
        callback()
        checks.append({"name": name, "passed": True, "seconds": round(time.monotonic() - begin, 2)})
        print(f"PASS {name}", flush=True)

    try:
        wait_for(args.url, lambda value: value["broker_connected"], "MQTT subscription", timeout=120)

        def valid_publish():
            publish_demo(sequence_base + 1, 26.25, 48.5)
            value = wait_for(args.url, lambda value: value["seq"] == sequence_base + 1, "valid reading")
            assert value["temperature_c"] == 26.25 and value["data_status"] == "online"
            assert value["humidity_pct"] == 48.5

        check("authorized_device_publish_updates_api", valid_publish)
        check("anonymous_authentication_denied", lambda: require_denied("anonymous", "warehouse/cabinet-01/telemetry"))
        check("wrong_password_denied", lambda: require_denied("wrong", "warehouse/cabinet-01/telemetry"))
        check("device_other_topic_publish_denied", lambda: require_denied("device", "warehouse/cabinet-02/telemetry"))
        check("viewer_publish_denied", lambda: require_denied("viewer", "warehouse/cabinet-01/telemetry"))
        active_check = "iot_probe"
        iot = check_iot(simulation, sequence_base + 3)

        def iot_publish():
            if type(iot["puback"]) is not int or iot["puback"] != 0:
                raise CheckFailure("IoT publication did not receive a successful PUBACK")
            wait_for(args.url, lambda value: value["seq"] == sequence_base + 3, "viewer receipt from IoT")

        def device_cannot_read():
            if (type(iot["suback"]) is not int or iot["suback"] not in (0, 1, 0x87)
                    or type(iot["read_window_seconds"]) is not int or iot["read_window_seconds"] < 3):
                raise CheckFailure("Inconclusive MQTT read authorization probe")
            if iot["read_delivery"] is not False:
                raise CheckFailure("Publish-only device received telemetry")

        def dashboard_isolated():
            if iot["dashboard_tcp"] not in ("no_route", "timeout"):
                raise CheckFailure("IoT can reach dashboard or inconclusive error")

        check("iot_publish_reaches_storage", iot_publish)
        check("device_cannot_read_telemetry", device_cannot_read)
        checks[-1]["observation"] = {key: iot[key] for key in ("suback", "read_window_seconds", "read_delivery")}
        check("iot_cannot_connect_to_healthy_dashboard_ip", dashboard_isolated)
        checks[-1]["observation"] = iot["dashboard_tcp"]

        def legacy_reading():
            publish_demo(sequence_base + 4, 24.25)
            value = wait_for(args.url, lambda value: value["seq"] == sequence_base + 4, "legacy temperature-only reading")
            assert value["temperature_c"] == 24.25 and value["humidity_pct"] is None
            history = read_api(args.url, "/api/history?limit=1")
            assert history["readings"][0]["humidity_pct"] is None

        check("legacy_temperature_only_reading_has_unknown_humidity", legacy_reading)

        def humidity_boundaries():
            for offset, humidity in [(5, 0), (6, 100)]:
                sequence = sequence_base + offset
                publish_demo(sequence, 25.0, humidity)
                value = wait_for(args.url, lambda value: value["seq"] == sequence, f"humidity {humidity}")
                assert value["humidity_pct"] == humidity and value["data_status"] == "online"

        check("humidity_zero_and_hundred_percent_are_valid", humidity_boundaries)

        def reject_readings(cases):
            before = status(args.url)
            for offset, fields in enumerate(cases, start=20):
                payload = json.dumps(dict(device_id="cabinet-01", seq=sequence_base+offset, temperature_c=27) | fields)
                code, output = mqtt_publish("device", "warehouse/cabinet-01/telemetry", payload)
                if code != 0 or "not authori" in output.lower():
                    raise CheckFailure("Authorized malformed message did not reach broker")
            wait_for_rejections(args.url, before, len(cases))

        check("invalid_humidity_rejects_whole_reading_without_refresh", lambda: reject_readings(
            [{"humidity_pct": h} for h in (None, True, -0.1, 100.1, "50", float("nan"), float("inf"))]))
        check("invalid_payload_does_not_refresh_freshness", lambda: reject_readings(
            [{"seq": True}, {"device_id": "cabinet-02"}, {"temperature_c": float("inf")}, {"boot_id": "bad"}]))

        def stale():
            value = wait_for(args.url, lambda value: value["data_status"] == "stale", "20 second stale state", timeout=30)
            assert value["age_seconds"] >= value["offline_after_seconds"] == 20
            assert value["broker_connected"]

        check("twenty_second_telemetry_staleness", stale)

        def broker_fault():
            nonlocal broker_stopped
            require_target(simulation, args.url)
            broker_stopped = True
            compose("stop", "broker", capture=True)
            value = wait_for(args.url, lambda value: value["status"] == "broker_disconnected", "broker outage")
            assert not value["broker_connected"]

        check("broker_outage_visible_while_http_stays_available", broker_fault)

        def recovery():
            nonlocal broker_stopped
            check_ownership(simulation, idle=True)
            compose("start", "broker", capture=True)
            broker_stopped = False
            wait_for(args.url, lambda value: value["broker_connected"], "broker recovery", timeout=60)
            publish_demo(sequence_base + 40, 26.75, 52.25)
            value = wait_for(args.url, lambda value: value["seq"] == sequence_base + 40, "post-recovery reading")
            assert value["status"] == "online" and value["humidity_pct"] == 52.25

        check("broker_and_telemetry_recover", recovery)

        def persistent_restart():
            before = require_target(simulation, args.url)
            compose("restart", "dashboard", capture=True)
            value = wait_for(args.url, lambda value: value["broker_connected"] and value["seq"] == sequence_base + 40,
                             "persistent reading after dashboard restart", timeout=60)
            assert value["last_seen_at"] == before["last_seen_at"]
            assert value["temperature_c"] == before["temperature_c"]
            assert value["humidity_pct"] == before["humidity_pct"]
            if value["data_status"] not in ("awaiting_data", "stale") or value["storage_state"] != "unknown":
                raise CheckFailure("Stored history mistaken for a new live sample after restart")
            require_target(simulation, args.url)
            if simulation.source_digest() != source:
                raise CheckFailure("Dashboard source changed during verification")

        check("dashboard_restart_preserves_reading_and_receipt_time", persistent_restart)
    except (Exception, KeyboardInterrupt) as error:
        # Library exceptions may include command arguments, response bodies or credentials.
        failure = type(error).__name__
        if isinstance(error, (CheckFailure, SimulationError)) and str(error):
            failure = str(error)
        if isinstance(error, subprocess.CalledProcessError):
            failure = f"Docker command failed (exit {error.returncode})"
        checks.append({"name": active_check, "passed": False, "error": failure})
        print(f"FAIL {active_check} {failure}", file=sys.stderr, flush=True)
    finally:
        if broker_stopped:
            try:
                check_ownership(simulation, idle=True)
                compose("start", "broker", capture=True)
                wait_for(args.url, lambda row: row["broker_connected"], "restore subscription", timeout=60)
                require_target(simulation, args.url)
            except (Exception, KeyboardInterrupt):
                checks.append({"name": "restore_services", "passed": False,
                               "error": "Inspect the isolated simulation broker and dashboard."})
        args.output.parent.mkdir(parents=True, exist_ok=True)
        evidence = {
            "started_at": started,
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "scope": "Docker MQTT simulation",
            "project": simulation.project,
            "app_version": VERSION,
            "dashboard_source_sha256": source,
            "url": simulation.url,
            "hardware_validated": False,
            "passed": all(item["passed"] for item in checks),
            "checks": checks,
        }
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
        passed = sum(item["passed"] for item in checks)
        print(f"本机软件验收通过 {passed}/{len(checks)} 项，报告已保存至 {args.output}", flush=True)
    return 0 if evidence["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
