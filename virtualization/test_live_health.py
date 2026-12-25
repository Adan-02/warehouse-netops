"""Historical acceptance must not turn failed or absent live probes green."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

try:
    from . import collect_status
except ImportError:
    import collect_status


class StatusTests(unittest.TestCase):
    def test_legacy_acceptance_never_overrides_live_failure(self):
        acceptance=collect_status.summarize_acceptance({'old':{'passed':True,'observed_at':'2020-01-01T00:00:00Z'}})
        self.assertEqual(acceptance['state'],'passed')
        self.assertFalse(acceptance['is_live_health'])
        self.assertEqual(collect_status.combined_state(acceptance,{'state':'unhealthy'}),'unhealthy')
        self.assertEqual(collect_status.combined_state(acceptance,{'state':'unknown'}),'unknown')
        self.assertEqual(collect_status.combined_state(acceptance,{'state':'healthy'}),'healthy')
        self.assertEqual(collect_status.combined_state(acceptance,{'state':'healthy'},False),'unhealthy')

    def test_empty_acceptance_is_incomplete(self):
        self.assertEqual(collect_status.summarize_acceptance({})['state'],'incomplete')


class CollectorTests(unittest.TestCase):
    """Only temporary records and fake processes, consoles and audit clients."""
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.history = self.root / 'evidence'
        self.history.mkdir()
        for name in collect_status.HISTORY:
            (self.history / (name + '.json')).write_bytes(b'{"passed":true,"git_commit":"old"}')
        (self.root / 'guangzhou-before.json').write_bytes(b'{"baseline":true}')
        self.enterContext(patch.multiple(collect_status, PROJECT=self.root, PRIVATE=self.root))
        paths = SimpleNamespace(vmrun='fake-vmrun', vms=self.root)
        self.enterContext(patch.object(collect_status, 'load_paths', return_value=paths))
        self.cloud = self.enterContext(patch.object(collect_status, 'cloud_module'))
        self.cloud.return_value.audit.return_value = {'baseline': True}
        self.observe = self.enterContext(patch.object(collect_status, 'live_observation', return_value={'state': 'healthy'}))
        self.enterContext(patch.object(collect_status.subprocess, 'run', side_effect=self.run_fake))
        self.running = list(collect_status.VM_ROLES)
        self.broker = '"healthy" {"1883/tcp":[{"HostIp":"127.0.0.1"}]}'

    def run_fake(self, args, **kwargs):
        if args[0] == 'fake-vmrun':
            output = 'header\n' + '\n'.join(str(self.root / role / (role + '.vmx')) for role in self.running)
        elif args[0] == 'docker':
            output = self.broker if 'broker' in args[-1] else '"healthy" {"8080/tcp":[{"HostIp":"127.0.0.1"}]}'
            if output is None:
                raise FileNotFoundError('private detail')
        elif args[0] == 'git':
            output = 'current'
        else:
            raise AssertionError('unexpected command')
        return SimpleNamespace(stdout=output)

    def test_complete_history_retains_the_original_revision(self):
        report = collect_status.collect()
        self.assertTrue(report['passed'])
        self.assertEqual(report['status'], 'passed')
        self.assertEqual(report['probe_errors'], {})
        self.assertEqual(report['collector_git_commit'], 'current')
        self.assertEqual(report['reports']['virtual-matrix']['version'], 'old')

    def test_history_cli_is_offline_read_only_and_reports_missing_evidence(self):
        previous = self.history / 'virtual-verification.json'
        previous.write_text('original')
        for missing in (False, True):
            if missing:
                (self.history / 'virtual-matrix.json').unlink()
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(collect_status.main(['--history']), 2 if missing else 0)
            report = json.loads(output.getvalue())
            self.assertFalse(report['is_live_health'])
            self.assertEqual(report['state'], 'incomplete' if missing else 'passed')
        self.assertEqual(previous.read_text(), 'original')
        self.cloud.assert_not_called()
        self.observe.assert_not_called()
        collect_status.subprocess.run.assert_not_called()

    def test_one_invalid_history_row_does_not_hide_other_results(self):
        path = self.history / 'virtual-matrix.json'
        path.unlink()
        for raw in (None, b'{', b'\xff', b'[]', b'{}', b'{"passed":1}', b'{"passed":true,"status":"failed"}',
                    b'{"passed":true,"restoration":{"required":true,"attempted":true,"verified":false}}',
                    b'{"passed":true,"restoration":{"required":true,"attempted":false,"verified":true}}',
                    b'{"passed":true,"restoration":{"required":1}}', b'{"passed":true,"version":{"private":1}}',
                    b'{"passed":true,"observed_at":"not-a-time"}', br'{"passed":true,"version":"\ud800"}'):
            with self.subTest(raw=raw):
                if raw is not None:
                    path.write_bytes(raw)
                report = collect_status.collect()
                self.assertFalse(report['passed'])
                self.assertEqual(report['status'], 'incomplete')
                self.assertEqual(report['live_health']['state'], 'healthy')
                self.assertTrue(report['reports']['virtual-remote']['passed'])
                row = report['reports']['virtual-matrix']
                self.assertEqual(row['status'], 'missing' if raw is None else 'invalid')
                if raw is not None:
                    self.assertEqual(row['report_sha256'], hashlib.sha256(raw).hexdigest())

    def test_history_does_not_echo_private_restoration_details(self):
        flags = dict(required=True, attempted=True, verified=True)
        path = self.history / 'virtual-wan-disconnect.json'
        path.write_text(json.dumps(dict(passed=True, restoration=dict(flags, detail='private detail'))))
        report = collect_status.history()
        self.assertEqual(report['state'], 'passed')
        self.assertEqual(report['reports']['virtual-wan-disconnect']['restoration'], flags)
        self.assertNotIn('private detail', json.dumps(report))

    def test_missing_host_service_is_separate_from_healthy_vm_business(self):
        self.broker = None
        report = collect_status.collect()
        self.assertEqual(report['status'], 'incomplete')
        self.assertFalse(report['passed'])
        self.assertEqual(report['last_acceptance']['state'], 'passed')
        self.assertEqual(report['live_health']['state'], 'healthy')
        self.assertEqual(report['original_host_containers_state'], 'unknown')
        self.assertEqual(report['original_host_containers']['warehouse-netops-dashboard-1']['state'], 'healthy')
        self.assertNotIn('private detail', json.dumps(report))

    def test_stopped_vm_or_unprotected_host_cannot_yield_healthy_status(self):
        for running, broker in (([], self.broker), (self.running, '"healthy" {}'),
                                (self.running, '"healthy" {"1883/tcp":[{"HostIp":"0.0.0.0"}]}')):
            with self.subTest(running=running, broker=broker):
                self.running, self.broker = running, broker
                report = collect_status.collect()
                self.assertEqual(report['status'], 'unhealthy')
                self.assertFalse(report['passed'])
                self.assertEqual(report['live_health']['state'], 'healthy')

    def test_missing_baseline_and_unavailable_live_probe_stay_unknown(self):
        (self.root / 'guangzhou-before.json').unlink()
        self.observe.side_effect = TimeoutError('private detail')
        report = collect_status.collect()
        self.assertEqual(report['status'], 'unknown')
        self.assertIsNone(report['guangzhou_protected_baseline_unchanged'])
        self.assertEqual(report['live_health']['state'], 'unknown')
        self.assertTrue(report['historical_acceptance_passed'])
        self.assertNotIn('private detail', json.dumps(report))


if __name__=='__main__': unittest.main()
