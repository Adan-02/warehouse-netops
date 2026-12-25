"""No sockets. Compare the fixed drawings and policy with both router templates."""
from contextlib import redirect_stderr
import errno
import io
import json
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))
import probe_policy
from app.network_plan import POLICY, SERVICE_IP, SERVICES, warehouse_plan
from virtualization import lab_topology


class PlanTests(unittest.TestCase):
    def test_warehouse_matrix_and_console_clients_have_the_same_intent(self):
        plan = warehouse_plan()
        self.assertIs(plan["observed"], False)
        self.assertEqual(plan["destination"]["address"], "192.168.30.10")
        self.assertEqual(plan["destination"]["gateway"], "192.168.30.1")
        self.assertEqual({s["id"]: s["router_address"] for s in plan["sources"]},
                         {"office":"192.168.10.1", "iot":"192.168.20.1", "vpn":"10.89.0.2", "wan":"192.168.200.50"})
        self.assertEqual({s["id"]: sorted(s["allowed_ports"]) for s in plan["sources"]},
                         {"office": [8080], "iot": [1883], "vpn": [22, 8080], "wan": []})
        self.assertEqual(set(lab_topology.POLICY), {"office", "iot"})
        self.assertEqual(lab_topology.PORTS, (22, 1883, 8080))
        for role in lab_topology.POLICY:
            self.assertEqual(lab_topology.POLICY[role], probe_policy.POLICY[role])

    def test_static_service_accept_rules_match_the_planned_tcp_ports(self):
        # Only literal UCI service-forward entries. This is not a runtime fw4 check.
        for name in ("lab-router.sh", "virtual-router.sh"):
            script = (ROOT / "router" / name).read_text(encoding="utf-8")
            grants = {role: set() for role in POLICY}
            for block in re.findall(r"^config rule[^\n]*\n((?: +option [^\n]+\n)+)", script, re.M):
                rule = dict(re.findall(r"option (\w+) '([^']+)'", block))
                if rule.get("target") != "ACCEPT" or not rule.get("dest"):
                    continue
                self.assertEqual(rule["dest"], "service", name)
                self.assertEqual(rule["dest_ip"], SERVICE_IP, name)
                self.assertEqual(rule["proto"], "tcp", name)
                grants[rule["src"]].update(map(int, rule["dest_port"].split()))
            for role, ports in grants.items():
                self.assertEqual(ports, {p for p in SERVICES if POLICY[role][p]}, (name, role))


class BenchTests(unittest.TestCase):
    def test_wrong_target_role_or_timeout_rejected_before_io(self):
        for ip, args in (("0.0.0.0", []), ("192.168.10.0", []), ("192.168.10.1", []),
                         ("192.168.10.255", []), ("192.168.20.100", []),
                         ("192.168.10.2", ["--host", "192.168.30.11"]),
                         ("192.168.10.2", ["--timeout", "nan"])):
            with self.subTest(source=ip, args=args), patch("probe_policy.socket.socket") as sock, \
                    patch.object(sys, "argv", ["probe", "--role", "office", "--source-ip", ip, *args]), \
                    redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as result:
                probe_policy.main()
            self.assertEqual(result.exception.code, 2)
            sock.assert_not_called()

    def test_offline_bench_does_not_accept_vmware_management_endpoints(self):
        for role, lab, vm in (("vpn", "10.66.66.2", "10.89.0.1"), ("wan", "172.31.250.2", "192.168.200.1"),
                              ("wan", "172.31.250.2", "192.168.200.254")):
            self.assertEqual(probe_policy.client_address(role, lab), lab)
            with self.assertRaises(ValueError):
                probe_policy.client_address(role, vm)

    def test_three_timeouts_only_validate_tcp_symptoms(self):
        with patch.object(sys, "argv", ["probe", "--role", "wan", "--source-ip", "172.31.250.2"]), \
                patch("probe_policy.socket.socket"), patch("builtins.print") as output, \
                patch("probe_policy.socket.create_connection", side_effect=TimeoutError):
            self.assertEqual(probe_policy.main(), 0)
        report = json.loads(output.call_args.args[0])
        self.assertEqual(report["scope"], "physical_bench_tcp_only")
        self.assertFalse(report["firewall_verified"])
        self.assertTrue(all(item["needs_firewall_evidence"] for item in report["results"]))

    def test_refused_connection_cannot_stand_in_for_a_drop(self):
        with patch.object(sys, "argv", ["probe", "--role", "wan", "--source-ip", "172.31.250.2"]), \
                patch("probe_policy.socket.socket"), patch("builtins.print") as output, \
                patch("probe_policy.socket.create_connection", side_effect=ConnectionRefusedError):
            self.assertEqual(probe_policy.main(), 1)
        self.assertTrue(all(item["inconclusive"] for item in json.loads(output.call_args.args[0])["results"]))

    def test_unexpected_local_error_cannot_pass_a_deny_check(self):
        with patch.object(sys, "argv", ["probe", "--role", "wan", "--source-ip", "172.31.250.2"]), \
                patch("probe_policy.socket.socket"), patch("builtins.print"), \
                patch("probe_policy.socket.create_connection", side_effect=OSError(errno.EMFILE, "open")):
            self.assertEqual(probe_policy.main(), 1)


if __name__ == "__main__":
    unittest.main()
