"""Safety boundaries of the local simulator. No Docker daemon or user .env required."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from simulation import Simulation, SimulationError
import lab
import check_integration
import publish_sensor


class SimulationTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.legacy = self.root / ".env"
        self.legacy.write_text("DEMO_MODE=false\n")
        self.lab = Simulation(self.root, {})

    def test_idempotent_private_environment_does_not_flip_legacy_mode(self):
        self.lab.initialize()
        first = self.lab.path.read_bytes()
        self.lab.initialize()
        self.assertEqual(self.lab.path.read_bytes(), first)
        self.assertEqual(self.legacy.read_text(), "DEMO_MODE=false\n")
        self.assertNotIn(self.lab.project, ("warehouse-netops", ""))
        self.assertEqual(self.lab.url, "http://127.0.0.1:18080")
        self.assertNotIn("MQTT_VIEWER_PASSWORD", self.lab.path.with_name("device.env").read_text())

    def test_two_simulations_have_distinct_credentials_volumes_and_observers(self):
        other = Simulation(self.root, {"WAREHOUSE_COMPOSE_PROJECT":"warehouse-sim-check",
                                       "HTTP_BIND_PORT":"28080","MQTT_BIND_PORT":"21883"})
        self.lab.initialize()
        other.initialize()
        for key in ("WAREHOUSE_INSTANCE","WAREHOUSE_VOLUME_PREFIX","OBSERVATIONS_HOST_DIR",
                    "MQTT_DEVICE_PASSWORD","MQTT_VIEWER_PASSWORD","DASHBOARD_IMAGE"):
            with self.subTest(key=key):
                self.assertTrue(self.lab.settings()[key] != other.settings()[key])

    def test_unsafe_targets_rejected_before_preparation(self):
        for override in (
            {"WAREHOUSE_ENV_FILE":str(self.legacy)}, {"WAREHOUSE_COMPOSE_PROJECT":"warehouse-netops"},
            {"WAREHOUSE_VOLUME_PREFIX":"warehouse-netops"}, {"SERVICE_BIND_IP":"0.0.0.0"},
            {"DEMO_MODE":"false"}, {"OBSERVATIONS_HOST_DIR":"other"}, {"HTTP_BIND_PORT":"-1"},
            {"MQTT_DEVICE_PASSWORD":"unexpected"}, {"WAREHOUSE_SCENE":"bench"},
            {"WAREHOUSE_SCENE":"guangzhou"}, {"WAREHOUSE_SCENE":"vm-demo"},
            {"HTTP_BIND_PORT":"11883"}, {"WAREHOUSE_COMPOSE_PROJECT":"../other"},
            {"DOCKER_HOST":"tcp://remote.invalid:2375"},
        ):
            with self.subTest(key=next(iter(override))), self.assertRaises(SimulationError):
                Simulation(self.root, override).initialize()
        self.assertEqual(self.legacy.read_text(), "DEMO_MODE=false\n")

    def test_profile_drift_is_not_overwritten_or_accepted(self):
        self.lab.initialize()
        original = self.lab.path.read_text()
        for wrong in ("DEMO_MODE=false", "WAREHOUSE_SCENE=bench", "WAREHOUSE_VOLUME_PREFIX=warehouse-netops",
                      "WAREHOUSE_INSTANCE=wrong", "COMPOSE_FILE=other", "DASHBOARD_IMAGE=other"):
            key = wrong.split("=")[0]
            content = "\n".join(x for x in original.splitlines() if not x.startswith(key+"="))+"\n"+wrong+"\n"
            self.lab.path.write_text(content)
            with self.assertRaises(SimulationError):
                self.lab.initialize()
            self.assertEqual(self.lab.path.read_text(), content)
        self.lab.path.write_text(original)
        self.lab.path.with_name("device.env").write_text("DEMO_MODE=false\n")
        with self.assertRaises(SimulationError):
            self.lab.settings()

    def test_bad_endpoint_rejected_before_any_network_or_docker_command(self):
        self.lab.initialize()
        for url in ("http://127.0.0.1:8080", "http://remote.invalid:18080", self.lab.url+"/x"):
            with self.subTest(url=url), patch("lab.status") as http, patch("lab.compose") as compose:
                with self.assertRaises(SimulationError):
                    lab.require_target(self.lab, url)
                http.assert_not_called()
                compose.assert_not_called()

    def test_online_from_another_stack_or_non_demo_is_not_a_match(self):
        self.lab.initialize()
        identity = self.lab.settings()["WAREHOUSE_INSTANCE"]
        row = dict(device_id="cabinet-01", demo_mode=True, scene="local-demo", instance_id=identity)
        self.lab.verify(row)
        for field, value in (("demo_mode",False), ("device_id","other"), ("scene","vm-demo"),
                             ("instance_id","0"*32), ("demo_mode",1)):
            with self.assertRaises(SimulationError):
                self.lab.verify(row | {field:value})

    def test_refuses_to_publish_or_restore_when_target_unverified(self):
        with patch("lab.require_target", side_effect=SimulationError("wrong target")), patch("lab.compose") as compose:
            with self.assertRaises(SimulationError):
                lab.publish_demo(1, 23, 44)
            compose.assert_not_called()

    def test_integration_wrong_url_neither_runs_nor_restores_services(self):
        self.lab.initialize()
        report = self.root / "no-report.json"
        with patch("check_integration.local", return_value=self.lab), \
                patch("check_integration.compose") as compose, patch("lab.docker_query") as docker, \
                patch.object(sys, "argv", ["check", "--url", "http://127.0.0.1:8080",
                                            "--output", str(report)]), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(check_integration.main(), 1)
        compose.assert_not_called()
        docker.assert_not_called()
        self.assertFalse(report.exists())

    def inventory(self):
        self.lab.initialize()
        token = self.lab.settings()["WAREHOUSE_INSTANCE"]
        owned = f"{token} local-demo"
        project = self.lab.project
        app, iot = f"{project}_default", f"{project}_iot"
        rev = lab.input_digests()
        services = (f"{owned} broker running False b {iot},{app}|{rev['broker']}|127.0.0.1:11883->1883/tcp\n"
                    f"{owned} dashboard running False d {app}|{rev['dashboard']}|127.0.0.1:18080->8080/tcp")
        volumes = f"{project}_broker_data {owned}\n{project}_dashboard_data {owned}"
        networks = f"{app} {owned} bridge false\n{iot} {owned} bridge true"
        return services, volumes, networks, f"\n{owned} simulator running False s {iot}|{rev['simulator']}|8080/tcp"

    def verify_inventory(self, ps, vols, nets, *, extra_endpoint="", **options):
        names, details = [], []
        for net in nets.splitlines():
            name = net.split()[0]
            names.append(name)
            members = []
            for line in ps.splitlines():
                fields = line.partition("|")[0].split()
                if len(fields) == 7 and fields[3] == "running" and name in fields[-1].split(","):
                    members.append(fields[5])
            details.append(" ".join([net, *members, extra_endpoint]))
        with patch.dict(lab.os.environ, {}, clear=True), \
                patch("lab.docker_query", side_effect=["unix:///var/run/docker.sock", ps, vols,
                                                       "\n".join(names), "\n".join(details)]):
            return lab.check_ownership(self.lab, **options)

    def test_active_and_paused_topology_allow_only_the_broker_on_both_bridges(self):
        ps, vols, nets, stream = self.inventory()
        self.verify_inventory(ps, vols, nets, running=True, idle=True)
        full = self.verify_inventory(ps+stream, vols, nets, running=True)
        self.assertEqual(full["simulator"], "running")
        self.verify_inventory(ps+stream.replace("running", "exited"), vols, nets, running=True, idle=True)
        for wrong in (ps+stream.replace("_iot", "_default"), ps.replace("_default|", "_default,other|"),
                      ps.replace(self.lab.project+"_iot,", ""), ps+stream.replace("_iot|", "_iot,other|")):
            with self.assertRaisesRegex(SimulationError, "网络接线"):
                self.verify_inventory(wrong, vols, nets, running=True)

    def test_foreign_endpoint_or_non_loopback_binding_cannot_pass(self):
        ps, vols, nets, stream = self.inventory()
        with self.assertRaisesRegex(SimulationError, "网络端点"):
            self.verify_inventory(ps+stream, vols, nets, extra_endpoint="foreign-container", running=True)
        for wrong in (ps.replace("127.0.0.1", "0.0.0.0"), ps.replace("11883", "18883"),
                      ps+", [::]:18080->8080/tcp", ps+stream.replace("|8080/tcp", "|127.0.0.1:4567->8080/tcp")):
            with self.assertRaisesRegex(SimulationError, "容器端口"):
                self.verify_inventory(wrong, vols, nets, running=True)

    def test_docker_context_is_resolved_once_for_the_cli_process(self):
        with patch.dict(lab.os.environ, {"DOCKER_CONTEXT":"local"}, clear=True), \
                patch("lab.docker_query", return_value="unix:///tmp/verified.sock") as query:
            lab.pin_local_engine()
            lab.pin_local_engine()
            self.assertNotIn("DOCKER_CONTEXT", lab.os.environ)
            self.assertEqual(lab.docker_env(self.lab)["DOCKER_HOST"], "unix:///tmp/verified.sock")
            query.assert_called_once()

    def test_stream_requires_two_readings_published_by_that_container(self):
        first = dict(device_id="cabinet-01", boot_id="a"*32, seq=1, temperature_c=23, humidity_pct=42)
        second = dict(first, seq=2)
        with patch("lab.compose") as logs:
            logs.return_value.stdout = "\n".join("SIMULATED PUBACK accepted "+json.dumps(value)
                                                for value in (first,second))
            self.assertTrue(lab.stream_published(self.lab, dict(first, status="online"), second))
            for wrong in (dict(second, boot_id="b"*32), dict(second, seq=3), dict(second, humidity_pct=43)):
                self.assertFalse(lab.stream_published(self.lab, first, wrong))

    def test_read_only_commands_allow_one_batch_while_stream_is_stopped(self):
        ps, vols, nets, stream = self.inventory()
        batch = stream.replace("False s ", "True t ")
        paused = stream.replace("running", "exited")
        for rows in (ps+batch, ps+paused+batch, ps+batch+paused):
            with self.assertRaises(SimulationError):
                self.verify_inventory(rows, vols, nets)
            result = self.verify_inventory(rows, vols, nets, running=True, allow_batch=True)
            self.assertEqual(result["batch"], "running")
        for rows in (ps+batch+stream, ps+batch+batch, ps+paused+paused, ps.replace("False", "True"),
                     ps+batch.replace("_iot", "_default"), ps+batch.replace("True", "unknown")):
            with self.assertRaises(SimulationError):
                self.verify_inventory(rows, vols, nets, running=True, allow_batch=True)

    def test_single_bridge_can_upgrade_but_cannot_pass_runtime_checks(self):
        ps, vols, nets, stream = self.inventory()
        old = ps.replace(self.lab.project+"_iot,", "")+stream.replace("_iot", "_default")
        self.verify_inventory(old, vols, nets.splitlines()[0], upgrading=True)
        with self.assertRaises(SimulationError):
            self.verify_inventory(old, vols, nets.splitlines()[0], running=True)
        self.verify_inventory(ps+stream.replace("_iot", "_default"), vols, nets,
                              running=True, upgrading=True)
        for running in (False, True):
            for wrong in (ps+stream.replace("_iot|", "_iot,external|"), ps.replace("_default|", "_default,other|")):
                with self.assertRaisesRegex(SimulationError, "网络接线"):
                    self.verify_inventory(wrong, vols, nets, running=running, upgrading=True)
        with self.assertRaises(SimulationError):
            self.verify_inventory(ps, vols, nets.splitlines()[0], running=True)

    def test_updated_mounts_invalidate_only_the_service_using_them(self):
        ps, vols, nets, stream = self.inventory()
        for role, digest in lab.input_digests().items():
            stale = (ps+stream).replace(digest, "")
            self.verify_inventory(stale, vols, nets, upgrading=True)
            with self.assertRaisesRegex(SimulationError, role):
                self.verify_inventory(stale, vols, nets, running=True)
        for files in lab.MOUNTED_INPUTS.values():
            for name in files:
                target = self.root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("baseline")
        for role, files in lab.MOUNTED_INPUTS.items():
            for name in files:
                before = lab.input_digests(self.root)
                (self.root / name).write_text("changed")
                after = lab.input_digests(self.root)
                self.assertEqual([key for key in before if before[key] != after[key]], [role])

    def test_foreign_compose_objects_and_second_publishers_are_rejected(self):
        ps, vols, nets, stream = self.inventory()
        for services, volumes, networks in (
                ("wrong "+ps, vols, nets), (ps, vols.replace("local-demo", "other"), nets),
                (ps, vols, nets.replace("local-demo bridge true", "other bridge true")),
                (ps, vols, nets.replace("true", "false")), (ps, vols, nets.replace("bridge", "other")),
                (ps, vols, nets+"\n"+nets.splitlines()[0]),
                (ps+stream.replace("running","restarting"), vols, nets)):
            with self.assertRaises(SimulationError):
                self.verify_inventory(services, volumes, networks, idle=True)

    def test_publisher_requires_demo_and_matching_instance_on_run(self):
        self.lab.initialize()
        device = self.lab.path.with_name("device.env")
        token = self.lab.settings()["WAREHOUSE_INSTANCE"]
        with patch.dict(lab.os.environ, {"WAREHOUSE_INSTANCE":token, "WAREHOUSE_SCENE":"local-demo",
                                         "DEMO_MODE":"true"}, clear=True):
            name, _ = publish_sensor.read_credentials(device, require_demo=True)
            self.assertEqual(name, "cabinet-01")
            with patch.dict(lab.os.environ, WAREHOUSE_INSTANCE="f"*32), \
                    self.assertRaises(publish_sensor.PublisherError):
                publish_sensor.read_credentials(device, require_demo=True)
        for suffix in ("", "DEMO_MODE=false\n", "DEMO_MODE=true\nWAREHOUSE_SCENE=bench\n"):
            device.write_text("MQTT_DEVICE_PASSWORD=fake\n"+suffix)
            with self.assertRaises(publish_sensor.PublisherError):
                publish_sensor.read_credentials(device, require_demo=True)

    def test_only_one_command_controls_each_instance_and_lock_is_released(self):
        self.lab.initialize()
        other = Simulation(self.root, {"WAREHOUSE_COMPOSE_PROJECT":"warehouse-sim-other"})
        other.initialize()
        with self.lab.control(), other.control():
            with self.assertRaises(SimulationError), self.lab.control():
                self.fail("Another operation acquired the same lock")
        with self.lab.control():
            with self.assertRaises(KeyboardInterrupt):
                with other.control():
                    raise KeyboardInterrupt
        with other.control():
            self.assertTrue(other.path.exists())

    def test_command_line_browser_opens_only_after_verified_start(self):
        self.lab.initialize()
        with patch("lab.local", return_value=self.lab), patch("lab.check_ownership"), \
                patch("lab.compose"), patch("lab.require_target"), patch("lab.wait_for_stream") as wait, \
                patch("lab.webbrowser.open") as opened, contextlib.redirect_stdout(io.StringIO()), \
                patch.object(sys, "argv", ["lab", "simulate", "--open"]):
            wait.side_effect = SimulationError("stale")
            with self.assertRaises(SimulationError):
                lab.main()
            opened.assert_not_called()
            wait.side_effect = None
            lab.main()
            opened.assert_called_once_with(self.lab.url)

    def test_rejects_remote_context_even_when_host_environment_looks_local(self):
        self.lab.initialize()
        with patch.dict(lab.os.environ, {"DOCKER_HOST":"unix:///tmp/docker.sock", "DOCKER_CONTEXT":"remote"}), \
                patch("lab.docker_query", return_value="ssh://other.invalid") as inspect:
            with self.assertRaises(SimulationError):
                lab.check_ownership(self.lab)
            inspect.assert_called_once()

    def test_evidence_paths_cannot_overwrite_previous_files_or_runtime(self):
        self.lab.initialize()
        report = self.root / "audit.json"
        report.write_text("earlier evidence")
        for path in (report, self.lab.path, self.lab.path.with_name("test.json")):
            with patch("check_integration.local", return_value=self.lab), \
                    patch("check_integration.require_target") as preflight, \
                    patch.object(sys, "argv", ["check", "--output", str(path)]), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(check_integration.main(), 1)
                preflight.assert_not_called()
        self.assertEqual(report.read_text(), "earlier evidence")
        self.lab.settings()

    def test_disabled_runtime_never_starts_a_simulator_even_with_demo_credentials(self):
        self.lab.initialize()
        device = self.lab.path.with_name("device.env")
        device.write_text("MQTT_DEVICE_PASSWORD=fake\nDEMO_MODE=true\nWAREHOUSE_SCENE=vm-demo\n")
        for environment in ({"DEMO_MODE":"false"}, {"WAREHOUSE_SCENE":"bench"}):
            with patch.dict(lab.os.environ, environment, clear=True), self.assertRaises(publish_sensor.PublisherError):
                publish_sensor.read_credentials(device, require_demo=True)

    def test_evidence_must_include_the_correct_version(self):
        self.lab.initialize()
        expected = dict(device_id="cabinet-01", demo_mode=True, scene="local-demo",
                        instance_id=self.lab.settings()["WAREHOUSE_INSTANCE"])
        with patch("lab.check_ownership"), patch("lab.status", return_value=expected), \
                patch("lab.read_api", return_value={"version":"old"}), self.assertRaises(SimulationError):
            lab.require_target(self.lab)

    def test_finite_demo_uses_the_same_iot_publisher_as_the_stream(self):
        self.lab.initialize()
        with patch("lab.local", return_value=self.lab), patch("lab.require_target") as target, \
                patch("lab.compose") as command, patch.object(sys, "argv", [
                    "lab", "demo", "--count", "3", "--interval", "0", "--scenario", "high-humidity"]):
            lab.main()
        target.assert_called_once_with(self.lab)
        command.assert_called_once_with("run", "--rm", "--no-deps", "-T", "simulator", "--count", "3",
                                        "--interval", "0.0", "--scenario", "high-humidity")

    def test_verify_cleans_only_the_temporary_instance_and_preserves_failure_status(self):
        self.lab.initialize()
        previous = self.lab.path.read_bytes()
        with patch("lab.SERVER", self.root), patch("lab.check_ownership", return_value={}), \
                patch("lab.docker_query", return_value=""), patch("lab.start_services") as start, \
                patch("lab.compose") as docker, patch("lab.subprocess.run") as run, \
                patch.dict(lab.os.environ, {"HTTP_BIND_PORT":"28080", "SIM_USER":"unexpected"}, clear=True):
            run.return_value.returncode = 1
            self.assertEqual(lab.verify(), 1)
            sim = start.call_args.args[0]
            self.assertTrue(sim.project.startswith("warehouse-sim-check-"))
            self.assertNotEqual(sim.fixed["HTTP_BIND_PORT"], sim.fixed["MQTT_BIND_PORT"])
            self.assertEqual(run.call_args.kwargs["env"]["WAREHOUSE_COMPOSE_PROJECT"], sim.project)
            self.assertEqual(lab.docker_env(sim)["HTTP_BIND_PORT"], sim.fixed["HTTP_BIND_PORT"])
            self.assertNotEqual(lab.docker_env(sim)["SIM_USER"], "unexpected")
            docker.assert_called_once_with("--profile", "stream", "down", "--volumes", instance=sim)
        self.assertFalse(sim.path.parent.exists())
        self.assertEqual(self.lab.path.read_bytes(), previous)

    def test_temporary_probe_missing_its_run_id_must_self_remove_before_teardown(self):
        with patch("lab.check_ownership", side_effect=[{"batch":"running"}, {}]) as inventory, \
                patch("lab.time.sleep") as sleep, patch("lab.docker_query") as docker:
            lab.wait_for_probe_exit(self.lab)
            self.assertEqual(inventory.call_count, 2)
            sleep.assert_called_once()
            docker.assert_not_called()
        with patch("lab.check_ownership", return_value={"batch":"running"}), \
                patch("lab.time.monotonic", side_effect=[0,66]), self.assertRaisesRegex(SimulationError, "未退出"):
            lab.wait_for_probe_exit(self.lab)

    def test_failed_docker_preflight_removes_only_temporary_files(self):
        self.lab.initialize()
        with patch("lab.SERVER", self.root), patch("lab.check_ownership", side_effect=OSError), \
                patch("lab.compose") as docker, patch.dict(lab.os.environ, {}, clear=True), self.assertRaises(OSError):
            lab.verify()
        docker.assert_not_called()
        self.assertEqual(list((self.root / "runtime").iterdir()), [self.lab.path.parent])

    def test_verify_never_tears_down_a_project_that_changed_identity(self):
        def replace_identity(sim):
            path = sim.path
            token = sim.settings()["WAREHOUSE_INSTANCE"]
            for item in (path, path.with_name("device.env")):
                item.write_text(item.read_text().replace(token, "a"*32))

        with patch("lab.SERVER", self.root), patch("lab.check_ownership", return_value={}), \
                patch("lab.docker_query", return_value=""), patch("lab.start_services", side_effect=replace_identity), \
                patch("lab.compose") as docker, patch("lab.subprocess.run"), \
                patch.dict(lab.os.environ, {}, clear=True), self.assertRaisesRegex(SimulationError, "身份已变化"):
            lab.verify()
        docker.assert_not_called()
