"""Exercise the offline launcher and its evidence criteria without Docker or a guest."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools import check_openwrt as check


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.enterContext(patch.object(check, "CACHE", self.cache))
        self.enterContext(patch.object(check, "EVIDENCE", self.root / "reports"))
        self.engine = self.enterContext(patch.object(check.lab, "pin_local_engine"))
        self.download = self.enterContext(patch.object(check.runtime, "download"))
        self.process = self.enterContext(patch.object(check.subprocess, "run"))

    def test_offline_by_default_and_never_replace_a_different_image(self):
        missing = self.cache / "none.gz"
        for args in ([], ["--prepare"]):
            with self.assertRaises(ValueError):
                check.main(["matrix", "--base", str(missing), *args])
        missing.write_bytes(b"old")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            check.main(["vpn", "--prepare", "--base", str(missing)])
        self.assertEqual(missing.read_bytes(), b"old")
        with self.assertRaises(ValueError):
            check.checked(self.cache / "absent.apk", "0" * 64)
        self.download.assert_not_called()
        self.process.assert_not_called()

    def test_public_snapshot_only_and_failure_status_propagates(self):
        def inspect(args, **options):
            self.assertTrue(options["capture_output"])
            self.assertEqual(args[args.index("--network")+1], "none")
            self.assertIn("--pull=never", args)
            self.assertIn("--rm", args)
            self.assertEqual(args[-1], "matrix")
            volumes = [v for v in args if v.startswith("type=bind")]
            self.assertEqual(len(volumes), 2)
            self.assertTrue(all(v.endswith(",readonly") for v in volumes))
            root = Path(volumes[1].split("source=")[1].split(",")[0])
            self.assertEqual(root.parent.parent, self.cache)
            self.assertTrue((root / "tests/openwrt/matrix.awk").is_file())
            self.assertFalse((root / "README.md").exists())
            return subprocess.CompletedProcess(args, 7, "QCHECK START\nprivate guest trace\n", "failure")
        self.process.side_effect = inspect
        base = self.root / "base.gz"
        base.write_bytes(b"fixture")
        with patch.object(check, "base_image", return_value=base), \
                patch.object(check.lab, "docker_query", return_value="local"), patch("builtins.print"):
            self.assertEqual(check.main(["matrix"]), 7)
            self.process.side_effect = None
            for last, rc in (("VERIFIED vpn", 1), ("", 1), ("VERIFIED matrix", 0)):
                self.process.return_value = subprocess.CompletedProcess([], 0, last, "")
                self.assertEqual(check.main(["matrix"]), rc)
        reports = [json.loads(p.read_bytes()) for p in check.EVIDENCE.glob("*.json")]
        self.assertEqual(len(reports), 4)
        self.assertEqual(sum(row["passed"] for row in reports), 1)
        self.assertNotIn("private guest trace", str(reports))
        self.assertEqual(self.engine.call_count, 4)
        self.assertEqual(list(self.cache.iterdir()), [])
        self.download.assert_not_called()

    def test_prepare_downloads_only_missing_locked_files(self):
        manifest = self.cache / "list"
        manifest.write_text(sha256(b"sample").hexdigest() + "  base/test.apk\n")
        self.download.side_effect = lambda url, path, expected: path.write_bytes(b"sample")
        check.vpn_packages(True, self.cache / "a", manifest)
        check.vpn_packages(False, self.cache / "b", manifest)
        self.download.assert_called_once()
        self.assertEqual((self.cache / "b/base/test.apk").read_bytes(), b"sample")
        (self.cache / "vpn/base/test.apk").write_bytes(b"stale")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            check.vpn_packages(True, self.cache / "c", manifest)
        self.download.assert_called_once()


@unittest.skipUnless(shutil.which("awk"), "requires awk")
class VerdictTests(unittest.TestCase):
    def sample(self, phase):
        rows = ["QCHECK fw4 table before 1", "QCHECK fw4 table after 1", "QCHECK WireGuard authenticated",
                "QCHECK WAN up=false", "QCHECK WAN up=true", f"PHASE 100 {phase}", f"PHASE 148 {phase}-end"]
        for zone, allowed in [("office", {"8080", "self"}), ("iot", {"1883", "self"}),
                              ("wan", set()), ("vpn", {"22", "8080"}), ("service", {"22", "1883", "8080"})]:
            down = phase == "OUTAGE" and zone in ("wan", "vpn")
            rows.append(f"ENDPOINT {zone} src gw")
            rows += [f"COUNT {phase}-start {zone} 0", f"COUNT {phase}-end {zone} {0 if down else 10}"]
            ports = ["22", "1883", "8080"]
            if zone in ("office", "iot"):
                ports += ["self", "peer"]
            for port in ports:
                permit = port in allowed and not down
                for ts in (110, 130):
                    rows.append(f"TCP {ts} {zone} {port} " + ("CONNECT" if permit else "TIMEOUT"))
                if zone != "service" and port != "self":
                    rows += [f"FLOW {phase} pre-{zone}-{port} {0 if down else 2}",
                             f"FLOW {phase} post-{zone}-{port} {2 if permit else 0}"]
        return "\n".join(rows) + "\n"

    def verdict(self, phase, rows, expected):
        result = subprocess.run(["awk", "-v", "vpn=1", "-v", "phase="+phase, "-f", "matrix.awk"],
                                cwd=check.TESTS, input=rows, text=True, capture_output=True)
        self.assertEqual(result.returncode, expected, result.stderr + result.stdout)

    def test_all_stages_and_data_loss(self):
        for stage in ("BASE", "OUTAGE", "RESTORED"):
            with self.subTest(stage=stage):
                rows = self.sample(stage)
                self.verdict(stage, rows, 0)
                for original, replacement in (("table after 1", "table after 2"),
                        ("WAN up=true", "WAN up=false"), ("WireGuard authenticated", "missing"),
                        ("TCP 130 office 8080 CONNECT", ""), ("TCP 110 wan 22 TIMEOUT", "TCP 110 wan 22 CONNECT"),
                        ("pre-office-1883 2", "pre-office-1883 0"), ("post-iot-8080 0", "post-iot-8080 1"),
                        ("post-vpn-1883 0", "post-vpn-1883 unknown")):
                    self.verdict(stage, rows.replace(original, replacement), 1)
                self.verdict(stage, rows + "TCP 80 iot peer CONNECT\n", 1)
        self.verdict("OUTAGE", self.sample("OUTAGE").replace("pre-vpn-22 0", "pre-vpn-22 1"), 1)
        for stage in ("BASE", "OUTAGE", "RESTORED"):
            for error in ("UNREACHABLE", "ERROR-1", "REFUSED", "CONNECT"):
                expected = 0 if stage == "OUTAGE" and error == "UNREACHABLE" else 1
                self.verdict(stage, self.sample(stage).replace("wan 22 TIMEOUT", "wan 22 " + error), expected)


if __name__ == "__main__":
    unittest.main()
