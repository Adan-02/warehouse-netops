"""Run in an offline, throwaway Linux container. UCI and fw4 are test doubles."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import unittest

if os.environ.get("WAREHOUSE_DISPOSABLE_CONTAINER") != "1" or not Path("/.dockerenv").exists():
    raise SystemExit("Requires a disposable container with WAREHOUSE_DISPOSABLE_CONTAINER=1")

ROOT = Path("/etc/warehouse-firewall-trial")
LIVE = Path("/etc/config/firewall")
PROGRAM = Path("/usr/libexec/warehouse-firewall-trial")
FIXTURE = Path("/tmp/trial-fixture")
ID = "a" * 32
NEXT = "b" * 32
RULE = "firewall.iot_mqtt"
ORIGINAL = {RULE: "rule", RULE + ".name": "Warehouse-IoT-MQTT", RULE + ".src": "iot", RULE + ".dest": "service",
            RULE + ".dest_ip": "192.168.30.10", RULE + ".proto": "tcp",
            RULE + ".dest_port": "1883", RULE + ".family": "ipv4", RULE + ".target": "ACCEPT",
            "firewall.office_dashboard.dest_port": "8080"}


def executable(path, source):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(source)
    path.chmod(0o755)


class FirewallTrial(unittest.TestCase):
    def setUp(self):
        for directory in (ROOT, FIXTURE):
            if directory.exists():
                shutil.rmtree(directory)
        FIXTURE.mkdir()
        self.calls = FIXTURE / "calls"
        self.env = dict(os.environ, PATH=str(FIXTURE) + ":" + os.environ["PATH"])
        source = Path(__file__).resolve().parents[1] / "trial"
        executable(PROGRAM, (source / "transaction.sh").read_text())
        executable(Path("/etc/rc.d/S18warehouse-firewall-trial"), (source / "boot-recover").read_text())
        LIVE.parent.mkdir(exist_ok=True)
        LIVE.write_text(json.dumps(ORIGINAL, indent=2))
        self.original = LIVE.read_bytes()
        self.kernel = FIXTURE / "kernel"
        shutil.copyfile(LIVE, self.kernel)
        executable(FIXTURE / "uci", '''#!/usr/bin/env python3
# In UCI -P selects a change path AND disables commits. A read from the
# same change directory may still see the staged edits.
import json, pathlib, sys
args=sys.argv[1:]
folder=pathlib.Path('/etc/config')
delta=None
commit=True
while args and args[0].startswith('-'):
    flag=args.pop(0)
    if flag in ('-c','-P','-t'):
        value=pathlib.Path(args.pop(0))
        if flag=='-c': folder=value
        else:
            delta=value/'firewall'
            commit=flag!='-P'
cmd=args.pop(0)
if cmd=='changes':
    if pathlib.Path('/tmp/trial-fixture/edits').exists(): print('firewall.external=yes')
    sys.exit(0)
path=folder/'firewall'
data=json.loads((delta if delta and delta.is_file() else path).read_bytes())
if cmd=='get':
    if args[0] not in data: sys.exit(1)
    print(data[args[0]])
elif cmd=='set':
    key,value=args[0].split('=',1);data[key]=value;delta.write_text(json.dumps(data))
elif cmd=='commit':
    if commit and not pathlib.Path('/tmp/trial-fixture/no_commit').exists():
        if pathlib.Path('/tmp/trial-fixture/format_only').exists():
            data=json.loads(path.read_bytes())
        path.write_text(json.dumps(data))
        delta.unlink()
else: sys.exit(1)
''')
        executable(FIXTURE / "nft", '''#!/usr/bin/env python3
import json, pathlib, sys
path=pathlib.Path('/tmp/trial-fixture')
config=json.loads((path/'kernel').read_bytes())
if sys.argv[1:6]!=['-n','list','chain','inet','fw4']: sys.exit(1)
chain=sys.argv[6]
print('table inet fw4 {')
print(' chain '+chain+' {')
if chain=='forward':
    print(' type filter hook forward priority 0; policy drop;')
    print(' ct state vmap { 0x1 : drop, 0x2 : accept, 0x4 : accept } comment "!fw4: Handle forwarded flows"')
    if not (path/'no_dispatch').exists():
        print(' iifname "br-iot" jump forward_iot comment "!fw4: Handle iot IPv4/IPv6 forward traffic"')
elif chain=='accept_to_service':
    print(' oifname "br-service" counter packets 18 bytes 1260 accept comment "!fw4: accept service IPv4/IPv6 traffic"')
elif chain=='forward_iot':
    if (path/'extra_rule').exists(): print(' accept')
    if config.get('firewall.iot_mqtt.enabled')!='0':
        src='ip saddr 192.168.20.100 ' if config.get('firewall.iot_mqtt.src_ip') else ''
        print(' '+src+'ip daddr 192.168.30.10 tcp dport 1883 counter packets 11 bytes 692 jump accept_to_service comment "!fw4: Warehouse-IoT-MQTT"')
    print(' counter packets 0 bytes 0 drop comment "!fw4: Warehouse-iot-forward-deny"')
    print(' jump drop_to_iot')
else: sys.exit(1)
print(' }')
print('}')
''')
        executable(FIXTURE / "ubus", "#!/bin/sh\necho guard\n")
        executable(FIXTURE / "jsonfilter", "#!/bin/sh\ncat >/dev/null\necho true\n")
        executable(FIXTURE / "fw4", '''#!/bin/sh
echo "$1" >> /tmp/trial-fixture/calls
if [ -f /tmp/trial-fixture/fail_reload ] && [ "$1" = reload ]; then exit 1; fi
if [ -f /tmp/trial-fixture/reject_once ] && [ "$1" = check ]; then
    rm /tmp/trial-fixture/reject_once; exit 1
fi
if [ "$1" = reload ] && [ ! -f /tmp/trial-fixture/skip_load ]; then
    cp /etc/config/firewall /tmp/trial-fixture/kernel
fi
exit 0
''')

    def invoke(self, *args, check=True):
        result = subprocess.run([str(PROGRAM), *args], env=self.env, text=True,
                                capture_output=True, timeout=12)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
        return json.loads(result.stdout) if result.stdout.strip() else None

    def start(self, candidate="sensor-only"):
        return self.invoke("start", ID, candidate)

    def test_existing_unowned_journal_is_preserved(self):
        ROOT.mkdir()
        other = ROOT / "existing"
        other.write_text("keep")
        self.invoke("start", ID, "sensor-only", check=False)
        self.assertEqual(other.read_text(), "keep")
        self.assertEqual(LIVE.read_bytes(), self.original)
        self.assertFalse((ROOT / "pending").exists())

    def test_successful_commit_must_materialize_the_intended_rule(self):
        for flag in ("no_commit", "format_only"):
            with self.subTest(flag=flag):
                marker = FIXTURE / flag
                marker.touch()
                self.invoke("start", ID, "sensor-only", check=False)
                marker.unlink()
                self.assertEqual(self.invoke("status", ID)["state"], "unknown")
                self.assertEqual(LIVE.read_bytes(), self.original)
                self.assertFalse(self.calls.exists())
                self.assertFalse((ROOT / "pending").exists())

    def test_already_scoped_is_not_a_successful_change(self):
        for identifier, addr in ((ID, "192.168.20.100"), (NEXT, "192.168.20.100/32")):
            LIVE.write_text(json.dumps(ORIGINAL | {RULE + ".src_ip": addr}))
            shutil.copyfile(LIVE, self.kernel)
            result = self.invoke("start", identifier, "sensor-only")
            self.assertEqual(result["state"], "unchanged")
            self.assertEqual(result["verified_policy"], "sensor-only")
            self.assertIsNone(result["applied_at"])
            self.assertFalse(self.calls.exists())
            self.assertFalse((ROOT / "pending").exists())
            self.assertEqual(self.invoke("confirm", identifier), result)

    def test_reload_success_without_runtime_change_is_rolled_back(self):
        (FIXTURE / "skip_load").touch()
        result = self.start()
        self.assertEqual(result["state"], "rolled_back")
        self.assertIsNone(result["applied_at"])
        self.assertIsNone(result["verified_policy"])
        self.assertEqual(LIVE.read_bytes(), self.original)

    def test_drift_in_runtime_dispatch_or_extra_allow_blocks_confirmation(self):
        result = self.start()
        self.assertEqual(result["verified_policy"], "sensor-only")
        for bad in ("no_dispatch", "extra_rule"):
            marker = FIXTURE / bad
            marker.touch()
            self.invoke("confirm", ID, check=False)
            self.assertEqual(self.invoke("status", ID)["state"], "pending")
            marker.unlink()
        self.kernel.write_bytes(self.original)
        self.invoke("confirm", ID, check=False)
        self.assertEqual(self.invoke("status", ID)["state"], "pending")

    def test_inconsistent_baseline_or_simultaneous_lab_trial_blocks_start(self):
        (FIXTURE / "extra_rule").touch()
        self.invoke("start", ID, "sensor-only", check=False)
        (FIXTURE / "extra_rule").unlink()
        lab = Path("/etc/warehouse-netops-guard")
        lab.mkdir(exist_ok=True)
        try:
            (lab / "active").write_text("test")
            self.invoke("start", ID, "sensor-only", check=False)
        finally:
            (lab / "active").unlink()
            lab.rmdir()
        self.assertFalse(self.calls.exists())

    def test_restoration_check_includes_kernel_policy(self):
        self.start("demo-block")
        (FIXTURE / "skip_load").touch()
        (ROOT / ID / "deadline").write_text("0")
        self.invoke("expire")
        self.assertEqual(self.invoke("status", ID)["state"], "recovery_failed")
        self.assertTrue((ROOT / "pending").exists())

    def test_good_candidate_can_be_confirmed_once(self):
        self.assertEqual(self.invoke("status", ID)["state"], "unknown")
        result = self.start()
        self.assertEqual(result["state"], "pending")
        self.assertIsNotNone(result["applied_at"])
        self.assertEqual(json.loads(LIVE.read_bytes()), ORIGINAL | {RULE + ".src_ip": "192.168.20.100"})
        self.assertEqual(self.start(), result)
        self.invoke("start", ID, "demo-block", check=False)
        self.invoke("start", NEXT, "demo-block", check=False)
        final = self.invoke("confirm", ID)
        self.assertEqual(final["state"], "confirmed")
        self.assertEqual(self.invoke("confirm", ID), final)
        self.assertEqual(self.start(), final)
        self.invoke("boot-recover")
        self.assertEqual(self.calls.read_text().splitlines(), ["check", "reload"])

    def test_timeout_returns_exact_original_after_client_exits(self):
        self.start("demo-block")
        self.assertEqual(json.loads(LIVE.read_bytes()), ORIGINAL | {RULE + ".enabled": "0"})
        self.invoke("confirm", ID, check=False)
        (ROOT / ID / "deadline").write_text("0")
        watchdog = subprocess.Popen([str(PROGRAM), "watch"], env=self.env)
        try:
            end = time.monotonic() + 8
            while (ROOT / "pending").exists() and time.monotonic() < end:
                time.sleep(.05)
        finally:
            watchdog.terminate()
            watchdog.wait(timeout=5)
        self.assertEqual(self.invoke("status", ID)["state"], "rolled_back")
        self.assertEqual(LIVE.read_bytes(), self.original)
        self.assertTrue(self.invoke("status", ID)["restored_at"])

    def test_late_confirmation_cannot_win_watchdog_race(self):
        self.start()
        (ROOT / ID / "deadline").write_text("0")
        self.assertEqual(self.invoke("confirm", ID)["state"], "rolled_back")
        self.assertEqual(LIVE.read_bytes(), self.original)

    def test_boot_restores_file_before_firewall_start(self):
        self.start("demo-block")
        self.invoke("boot-recover")
        self.assertEqual(LIVE.read_bytes(), self.original)
        self.assertEqual(self.invoke("status", ID)["state"], "rolled_back")
        self.assertEqual(self.calls.read_text().splitlines(), ["check", "reload"])
        self.invoke("boot-recover")
        self.invoke("expire")
        self.assertEqual(self.calls.read_text().splitlines(), ["check", "reload"])

    def test_invalid_candidate_and_unready_baseline_leave_config_alone(self):
        self.invoke("start", "../escape", "sensor-only", check=False)
        self.invoke("start", ID, "arbitrary", check=False)
        (FIXTURE / "edits").touch()
        self.invoke("start", ID, "sensor-only", check=False)
        self.assertEqual(LIVE.read_bytes(), self.original)
        (FIXTURE / "edits").unlink()
        LIVE.write_text(json.dumps(ORIGINAL | {RULE + ".dest": "elsewhere"}))
        self.invoke("start", ID, "sensor-only", check=False)
        self.assertFalse((ROOT / "pending").exists())
        self.assertFalse(self.calls.exists())

    def test_rejected_preflight_reloads_original_and_preserves_result(self):
        (FIXTURE / "reject_once").touch()
        result = self.start("demo-block")
        self.assertEqual(result["state"], "rolled_back")
        self.assertIsNone(result["applied_at"])
        self.assertEqual(LIVE.read_bytes(), self.original)

    def test_manual_edit_during_trial_is_preserved_for_recovery(self):
        self.start()
        LIVE.write_text(json.dumps(ORIGINAL | {"firewall.manual": "change"}))
        self.invoke("confirm", ID, check=False)
        (ROOT / ID / "deadline").write_text("0")
        self.invoke("expire")
        self.assertEqual(self.invoke("status", ID)["state"], "recovery_failed")
        self.assertIn("firewall.manual", json.loads(LIVE.read_bytes()))
        self.invoke("start", NEXT, "sensor-only", check=False)

    def test_failed_live_restoration_keeps_backup_and_blocks_new_trials(self):
        self.start("demo-block")
        (FIXTURE / "fail_reload").touch()
        (ROOT / ID / "deadline").write_text("0")
        self.invoke("expire")
        result = self.invoke("status", ID)
        self.assertEqual(result["state"], "recovery_failed")
        self.assertIsNone(result["restored_at"])
        self.assertEqual((ROOT / ID / "original").read_bytes(), self.original)
        self.invoke("start", NEXT, "sensor-only", check=False)
        self.invoke("boot-recover")
        self.assertEqual(self.invoke("status", ID)["state"], "rolled_back")

    def test_uncommitted_firewall_delta_blocks_runtime_restore(self):
        self.start("demo-block")
        (FIXTURE / "edits").touch()
        (ROOT / ID / "deadline").write_text("0")
        self.invoke("expire")
        self.assertEqual(self.invoke("status", ID)["state"], "recovery_failed")
        self.assertTrue((ROOT / "pending").exists())
        self.assertEqual(self.calls.read_text().splitlines(), ["check", "reload"])


if __name__ == "__main__":
    unittest.main()
