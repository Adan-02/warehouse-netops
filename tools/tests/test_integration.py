"""Exercise the software acceptance logic without Docker, sockets or a real configuration."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_integration as integration
import iot_check


def reading(seq=6, temperature=25, humidity=100, rejected=10):
    return dict(seq=seq, temperature_c=temperature, humidity_pct=humidity, last_seen_at="unchanged",
                status="online", data_status="online", broker_connected=True,
                counters={"accepted": 5, "rejected": rejected})


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.sim = SimpleNamespace(project="warehouse-sim-test", url="http://127.0.0.1:28080",
                                   server=Path(directory.name), control=Mock(), source_digest=Mock(return_value="a"*64))

    def test_default_project_and_invalid_arguments_fail_for_distinct_reasons(self):
        self.sim.project = integration.DEFAULT_PROJECT
        output = self.sim.server / "test.json"
        for path, url, reason in ((output, self.sim.url, "python tools/lab.py verify"),
                                  (output, "http://127.0.0.1:8080", "URL"),
                                  (self.sim.server / "runtime/test.json", self.sim.url, "JSON")):
            errors = io.StringIO()
            with self.subTest(reason=reason), patch.object(integration, "local", return_value=self.sim), \
                    patch.object(sys, "argv", ["check", "--url", url, "--output", str(path)]), \
                    redirect_stderr(errors):
                self.assertEqual(integration.main(), 1)
                self.assertIn(reason, errors.getvalue())
                self.assertFalse(path.exists())
        self.sim.control.assert_not_called()

    def run_report(self, *, publish_error=None, restart_status="awaiting_data", **probe_changes):
        output = self.sim.server / f"{len(list(self.sim.server.iterdir()))}.json"
        args = SimpleNamespace(url=self.sim.url, output=output)
        probe = dict(puback=0, suback=1, read_window_seconds=3, read_delivery=False, dashboard_tcp="no_route")
        recovered = reading(40, 26.75, 52.25)
        rows = [
            reading(), reading(1, 26.25, 48.5), reading(3), reading(4, 24.25, None), reading(5, 25, 0), reading(),
            reading(), reading(rejected=16), reading(rejected=17),  # 7 rejected, one still pending at first
            reading(rejected=17), reading(rejected=21),
            dict(data_status="stale", broker_connected=True, age_seconds=20, offline_after_seconds=20),
            dict(status="broker_disconnected", broker_connected=False), reading(), recovered,
            dict(recovered, data_status=restart_status, storage_state="unknown"),
        ]
        log = io.StringIO()
        with patch.multiple(integration, status=Mock(side_effect=rows), publish_demo=Mock(side_effect=publish_error),
                            require_denied=Mock(), check_iot=Mock(return_value=probe | probe_changes),
                            read_api=Mock(return_value={"readings": [{"humidity_pct": None}]}),
                            mqtt_publish=Mock(return_value=(0, "")), require_target=Mock(return_value=recovered),
                            check_ownership=Mock(), compose=Mock()), \
                patch.object(integration.time, "time_ns", return_value=0), \
                patch.object(integration.time, "sleep") as sleep, redirect_stdout(log), redirect_stderr(log):
            code = integration.run_checks(self.sim, args)
            if code == 0:
                self.assertEqual(integration.mqtt_publish.call_count, 11)
                sleep.assert_called_once_with(0.5)
        report = json.loads(output.read_text(encoding="utf-8"))
        self.assertNotIn("private-value", log.getvalue() + str(report))
        self.assertEqual(code, 0 if report["passed"] else 1)
        self.assertEqual(report["passed"], all(item["passed"] for item in report["checks"]))
        return report

    def test_success_waits_for_all_rejections(self):
        report = self.run_report()
        self.assertTrue(report["passed"], report["checks"][-1])
        self.assertEqual(len(report["checks"]), 16)
        self.assertEqual(report["dashboard_source_sha256"], "a"*64)

    def test_restart_must_not_claim_live_data_from_storage(self):
        report = self.run_report(restart_status="online")
        self.assertFalse(report["passed"])
        self.assertEqual(report["checks"][-1]["name"], "dashboard_restart_preserves_reading_and_receipt_time")
        self.assertTrue(self.run_report(restart_status="stale")["passed"])

    def test_empty_assertion_and_command_errors_are_named_sanitized_failures(self):
        for error in (AssertionError(), ValueError("private-value"),
                      subprocess.CalledProcessError(2, ["private-value"]), subprocess.TimeoutExpired("private-value", 5)):
            with self.subTest(error=type(error).__name__):
                report = self.run_report(publish_error=error)
                self.assertFalse(report["passed"])
                self.assertEqual(report["checks"][-1]["name"], "authorized_device_publish_updates_api")
                self.assertTrue(report["checks"][-1]["error"])

    def test_inconclusive_or_forbidden_iot_results_do_not_pass(self):
        for change in (dict(puback=135), dict(puback=False), dict(suback=128), dict(suback=True),
                       dict(read_window_seconds=1), dict(read_window_seconds=float("nan")),
                       dict(read_delivery=True), dict(dashboard_tcp="connected"), dict(dashboard_tcp="inconclusive")):
            with self.subTest(change=change):
                self.assertFalse(self.run_report(**change)["passed"])

    def test_rejections_require_exact_count_and_unchanged_reading(self):
        for change in (dict(counters={"accepted": 5, "rejected": 18}), dict(counters={"accepted": 6, "rejected": 17}),
                       dict(seq=7), dict(last_seen_at="new"), dict(humidity_pct=99), dict(temperature_c=26)):
            with self.subTest(change=change), patch.object(integration, "status", return_value=reading(rejected=17) | change), \
                    self.assertRaises(integration.CheckFailure):
                integration.wait_for_rejections(self.sim.url, reading(), 7)

    def test_missing_rejection_times_out_without_logging_raw_status(self):
        with patch.object(integration, "status", return_value=reading() | {"instance_id": "private-value"}), \
                patch.object(integration.time, "monotonic", side_effect=[0, 0, 46]), \
                patch.object(integration.time, "sleep"), self.assertRaises(integration.CheckFailure) as result:
            integration.wait_for_rejections(self.sim.url, reading(), 1)
        self.assertNotIn("private-value", str(result.exception))


class MqttDenialTests(unittest.TestCase):
    login_denied = "Client null received CONNACK (135)"
    login = "Client auto-123 received CONNACK (0)"
    denied = "Client auto-123 received PUBACK (Mid: 1, RC:135)"
    publish_denied = login + "\nClient auto-123 sending PUBLISH\n" + denied

    def test_login_and_publish_denials_have_different_acknowledgements_and_exit_codes(self):
        for role in ("anonymous", "wrong", "viewer", "device"):
            code, output = (135, self.login_denied) if role in ("anonymous", "wrong") else (0, self.publish_denied)
            with self.subTest(role=role), patch.object(integration, "mqtt_publish",
                                                       return_value=(code, output + "\nNot authorized\n")):
                integration.require_denied(role, "topic")

    def test_compose_exception_and_warning_streams_are_captured_without_echoing_them(self):
        refused = subprocess.CalledProcessError(135, ["private-value"], output="private-value",
                                                stderr=self.login_denied)
        blocked = subprocess.CompletedProcess(["private-value"], 0, stdout=self.publish_denied,
                                              stderr="Warning: Not authorized private-value")
        log = io.StringIO()
        with patch.object(integration, "compose", side_effect=[refused, blocked]) as compose, \
                redirect_stdout(log), redirect_stderr(log):
            integration.require_denied("anonymous", "topic")
            integration.require_denied("viewer", "topic")
        self.assertTrue(all(command.kwargs["capture"] for command in compose.call_args_list))
        self.assertEqual(log.getvalue(), "")

    def test_wrong_stage_missing_contradictory_or_ambiguous_acknowledgements_fail_without_raw_output(self):
        for role, code, output in (
            ("anonymous", 0, self.publish_denied), ("wrong", 0, self.login_denied),
            ("wrong", 135, "Not authorized"), ("anonymous", 135, self.login_denied + "\n" + self.denied),
            ("viewer", 135, self.login_denied), ("device", 135, self.publish_denied),
            ("viewer", 0, "Not authorized (reason code 135)"), ("device", 0, self.denied),
            ("viewer", 0, self.login), ("viewer", 0, self.denied + "\n" + self.login),
            ("viewer", 0, self.publish_denied + "\n" + self.denied),
            ("device", 0, self.publish_denied.replace("RC:135", "RC:0")),
            ("device", 0, self.publish_denied.replace("Mid: 1", "Mid: 2")),
            ("device", 0, self.publish_denied.replace("auto-123", "other", 1)),
        ):
            with self.subTest(role=role, code=code, output=output), \
                    patch.object(integration, "mqtt_publish", return_value=(code, "private-value\n" + output)), \
                    self.assertRaises(integration.CheckFailure) as failure:
                integration.require_denied(role, "topic")
            self.assertNotIn("private-value", str(failure.exception))


class ProbeContainerTests(unittest.TestCase):
    batch = "a1" * 32
    ip = "172.21.0.3"

    def setUp(self):
        self.sim = SimpleNamespace(project="warehouse-sim-test")
        self.ops = Mock()
        self.ops.compose.side_effect = [Mock(stdout="dashboard-id"), Mock(stdout=self.batch + "\n")]
        self.ops.query.side_effect = [self.ip, self.batch, ""]
        self.ops.ownership.return_value = {"batch": "running"}
        self.ops.run.return_value = Mock(stdout='{"puback":0}')
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.multiple(integration, require_target=self.ops.target, compose=self.ops.compose,
                                           docker_query=self.ops.query, check_ownership=self.ops.ownership))
        stack.enter_context(patch.object(integration.subprocess, "run", self.ops.run))
        stack.enter_context(patch.object(integration.time, "sleep", self.ops.sleep))

    def test_probe_checks_live_wiring_before_exec_and_waits_for_automatic_removal(self):
        self.ops.query.side_effect = [self.ip, self.batch, self.batch[:12], ""]
        self.assertEqual(integration.check_iot(self.sim, 17), {"puback": 0})
        self.assertEqual(self.ops.compose.call_args.args, ("run", "--rm", "--no-deps", "--detach", "--entrypoint",
                                                           "sleep", "simulator", "60"))
        self.ops.ownership.assert_called_once_with(self.sim, running=True, allow_batch=True)
        self.assertEqual(self.ops.run.call_args.args[0], ["docker", "exec", "-i", self.batch, "python", "-", self.ip, "17"])
        self.assertEqual(self.ops.run.call_args.kwargs["input"], Path(iot_check.__file__).read_text(encoding="utf-8"))
        poll = call("ps", "-aq", "--filter", "id=" + self.batch)
        self.assertEqual(self.ops.query.call_args_list[1:], [call("stop", "--time", "1", self.batch), poll, poll])
        self.assertEqual([item[0] for item in self.ops.method_calls],
                         ["target", "compose", "query", "compose", "ownership", "run", "query", "query",
                          "sleep", "query", "target"])

    def test_missing_or_ambiguous_container_id_cannot_be_used_for_exec_or_stop(self):
        for invalid in ("", self.batch[:12], "z" * 64, self.batch + "\n" + self.batch):
            self.ops.query.side_effect = [self.ip]
            self.ops.compose.side_effect = [Mock(stdout="dashboard-id"), Mock(stdout=invalid)]
            with self.subTest(invalid=invalid), self.assertRaises(integration.CheckFailure):
                integration.check_iot(self.sim, 17)
        self.ops.ownership.assert_not_called()
        self.ops.run.assert_not_called()
        self.assertTrue(all(command.args[0] == "inspect" for command in self.ops.query.call_args_list))

    def test_wrong_wiring_prevents_execution_but_still_cleans_up_exact_id(self):
        self.ops.ownership.side_effect = integration.SimulationError("invalid wiring")
        with self.assertRaises(integration.SimulationError):
            integration.check_iot(self.sim, 17)
        self.ops.run.assert_not_called()
        self.ops.query.assert_any_call("stop", "--time", "1", self.batch)

    def test_stopped_batch_cannot_be_probed(self):
        self.ops.ownership.return_value = {"batch": "exited"}
        with self.assertRaises(integration.CheckFailure):
            integration.check_iot(self.sim, 17)
        self.ops.run.assert_not_called()
        self.ops.query.assert_any_call("stop", "--time", "1", self.batch)

    def test_exec_timeout_still_cleans_up_exact_id(self):
        self.ops.run.side_effect = subprocess.TimeoutExpired("docker", 35)
        with self.assertRaises(subprocess.TimeoutExpired):
            integration.check_iot(self.sim, 17)
        self.ops.query.assert_any_call("stop", "--time", "1", self.batch)

    def test_dashboard_gone_after_probe_cannot_prove_network_isolation(self):
        self.ops.target.side_effect = [reading(), integration.SimulationError("dashboard unavailable")]
        with self.assertRaises(integration.SimulationError):
            integration.check_iot(self.sim, 17)
        self.ops.query.assert_any_call("stop", "--time", "1", self.batch)

    def test_stuck_removal_cannot_pass_or_stop_any_other_container(self):
        self.ops.query.side_effect = [self.ip, self.batch, self.batch[:12]]
        with patch.object(integration.time, "monotonic", side_effect=[0, 6]), \
                self.assertRaises(integration.CheckFailure):
            integration.check_iot(self.sim, 17)
        self.assertEqual([item for item in self.ops.query.call_args_list if item.args[0] == "stop"],
                         [call("stop", "--time", "1", self.batch)])
        self.ops.target.assert_called_once_with(self.sim)


class IotProbeTests(unittest.TestCase):
    def probe(self, codes, *, disconnected=False, delivery=False, mid=1):
        waits = []

        class ImmediateEvent(threading.Event):
            def wait(self, timeout):
                waits.append(timeout)
                return self.is_set()

        client = Mock()
        client.connect.return_value = 0
        client.subscribe.return_value = (0, 1)
        client.is_connected.return_value = True
        mqtt = Mock(MQTT_ERR_SUCCESS=0, Client=Mock(return_value=client))

        def start():
            client.on_connect(client, None, None, SimpleNamespace(is_failure=False), None)
            client.on_subscribe(client, None, mid, [SimpleNamespace(value=value) for value in codes], None)
            return 0

        def publish(*args, **kwargs):
            client.on_publish(client, None, 2, SimpleNamespace(value=0), None)
            if disconnected:
                client.on_disconnect()
            if delivery:
                client.on_message()
            return SimpleNamespace(rc=0, mid=2)

        client.loop_start.side_effect = start
        client.publish.side_effect = publish
        with patch.object(iot_check, "read_credentials", return_value=("cabinet-01", "private-value")), \
                patch.object(iot_check, "threading", SimpleNamespace(Event=ImmediateEvent)), \
                patch.object(iot_check, "viewer_access", return_value="timeout"):
            result = iot_check.check("172.21.0.3", 10, mqtt)
        self.assertFalse(mqtt.Client.call_args.kwargs["reconnect_on_failure"])
        self.assertEqual(waits, [5, 5, 3])
        self.assertNotIn("private-value", str(result))
        return result

    def test_only_granted_qos_or_explicit_access_denial_is_conclusive(self):
        for code in (0, 1, 0x87):
            with self.subTest(code=code):
                result = self.probe([code])
                self.assertEqual(result["suback"], code)
                self.assertIs(result["read_delivery"], False)
        self.assertIs(self.probe([1], delivery=True)["read_delivery"], True)

    def test_disconnect_malformed_or_unrelated_suback_cannot_prove_read_denial(self):
        for codes in ([], [1, 1], [2], [0x80], [0x83], [0x8F]):
            with self.subTest(codes=codes), self.assertRaises(RuntimeError):
                self.probe(codes)
        with self.assertRaises(RuntimeError):
            self.probe([1], mid=99)
        with self.assertRaises(RuntimeError):
            self.probe([1], disconnected=True)
