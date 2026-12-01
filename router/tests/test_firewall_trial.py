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
ORIGINAL = {RULE: "rule", RULE + ".src": "iot", RULE + ".dest": "service",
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
        executable(FIXTURE / "uci", '''#!/usr/bin/env python3
import json, pathlib, sys
args=sys.argv[1:]
folder=pathlib.Path('/etc/config')
while args and args[0].startswith('-'):
    flag=args.pop(0)
    if flag in ('-c','-P'):
        value=args.pop(0)
        if flag=='-c': folder=pathlib.Path(value)
cmd=args.pop(0)
if cmd=='changes':
    if pathlib.Path('/tmp/trial-fixture/edits').exists(): print('firewall.external=yes')
    sys.exit(0)
path=folder/'firewall'
data=json.loads(path.read_bytes())
if cmd=='get':
    if args[0] not in data: sys.exit(1)
    print(data[args[0]])
elif cmd=='set':
    key,value=args[0].split('=',1);data[key]=value;path.write_text(json.dumps(data))
elif cmd!='commit': sys.exit(1)
''')
        executable(FIXTURE / "ubus", "#!/bin/sh\necho guard\n")
        executable(FIXTURE / "jsonfilter", "#!/bin/sh\ncat >/dev/null\necho true\n")
        executable(FIXTURE / "fw4", '''#!/bin/sh
echo "$1" >> /tmp/trial-fixture/calls
if [ -f /tmp/trial-fixture/fail_reload ] && [ "$1" = reload ]; then exit 1; fi
if [ -f /tmp/trial-fixture/reject_once ] && [ "$1" = check ]; then
    rm /tmp/trial-fixture/reject_once; exit 1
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
