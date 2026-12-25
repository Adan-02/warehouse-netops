"""Exercise the controller without SSH, VMware or a real firewall."""
import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

try:
    from . import firewall_trial as trial
except ImportError:
    import firewall_trial as trial


IDENTIFIER = 'f' * 32
OLD = 'a' * 32
NEW = 'b' * 32
EPOCH = datetime(2026, 1, 1, tzinfo=timezone.utc)


class Site:
    def __init__(self):
        self.now = 0
        self.started = None
        self.candidate = None
        self.confirmed = False
        self.stall = False
        self.lose_start = self.lose_confirm = False
        self.never_restart = self.never_recover = False
        self.unexpected_flow = False
        self.confirm_calls = self.start_calls = 0

    def sample(self):
        elapsed = -1 if self.started is None else self.now - self.started
        boot = OLD
        stale = False
        seq = 300 + self.now // 5
        if elapsed >= 4 and not self.never_restart:
            blocked = self.candidate == 'demo-block' and not self.unexpected_flow
            if blocked and (elapsed < 180 or self.never_recover):
                seq = 301
                stale = elapsed >= 20
            else:
                boot = NEW
                seq = 1 + (elapsed - (180 if blocked else 4)) // 5
        stamp = (EPOCH + timedelta(seconds=self.now)).isoformat()
        return {'boot_id': boot, 'seq': 7 if self.stall else seq, 'healthy': not stale,
                'stale': stale, 'services_healthy': True, 'received_at': stamp}

    def router(self, action, identifier, candidate=None):
        if action == 'start':
            self.start_calls += 1
            self.started = self.now
            self.candidate = candidate
            if self.lose_start:
                return None
        if action == 'confirm':
            self.confirm_calls += 1
            assert self.now - self.started < 180
            self.confirmed = True
            if self.lose_confirm:
                return None
        state = ('confirmed' if self.confirmed else
                 'rolled_back' if self.now - self.started >= 180 else 'pending')
        return {'id': identifier, 'candidate': self.candidate, 'state': state,
                'verified_policy': self.candidate, 'applied_at': EPOCH.isoformat(),
                'restored_at': EPOCH.isoformat() if state == 'rolled_back' else None}

    def sleep(self, seconds):
        self.now += seconds


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.site = Site()
        self.messages = []
        self.operator = trial.Operator(self.site, clock=lambda: self.site.now,
                                       sleep=self.site.sleep, notify=self.messages.append)

    def exercise(self, candidate):
        journal = trial.Journal(self.directory, IDENTIFIER, candidate)
        result = self.operator.start(journal)
        self.assertEqual(json.loads(journal.path.read_text(encoding='utf-8')), result)
        return result

    def test_preflight_failure_prevents_start(self):
        self.site.stall = True
        self.assertEqual(self.exercise('sensor-only')['outcome'], 'preflight_failed')
        self.assertEqual(self.site.start_calls, 0)

    def test_confirms_new_lower_sequence_after_two_receipts(self):
        report = self.exercise('sensor-only')
        self.assertEqual(report['outcome'], 'confirmed')
        proof = next(e for e in report['timeline'] if e['event'] == 'confirm_requested')
        self.assertEqual(proof['first']['boot_id'], NEW)
        self.assertGreater(proof['latest']['seq'], proof['first']['seq'])
        self.assertLess(proof['latest']['seq'], 300)
        self.assertEqual(self.site.confirm_calls, 1)

    def test_missed_start_and_confirmation_acks_are_queried_not_replayed(self):
        self.site.lose_start = self.site.lose_confirm = True
        self.assertEqual(self.exercise('sensor-only')['outcome'], 'confirmed')
        self.assertEqual((self.site.start_calls, self.site.confirm_calls), (1, 1))

    def test_legacy_router_with_timestamp_but_no_policy_cannot_confirm(self):
        original = self.site.router

        def legacy(*args):
            row = original(*args)
            row.pop('verified_policy')
            return row

        self.site.router = legacy
        self.assertEqual(self.exercise('sensor-only')['outcome'], 'policy_unverified')
        self.assertEqual(self.site.confirm_calls, 0)

    def test_no_change_is_not_a_verified_trial(self):
        self.site.router = lambda *args: {
            'id': IDENTIFIER, 'candidate': 'sensor-only', 'state': 'unchanged',
            'applied_at': None, 'restored_at': None, 'verified_policy': 'sensor-only'}
        report = self.exercise('sensor-only')
        self.assertEqual(report['outcome'], 'unchanged')
        self.assertEqual(report['business'], 'unverified')
        self.assertFalse(any(event['event'] == 'confirm_requested' for event in report['timeline']))

    def test_old_live_stream_cannot_confirm(self):
        self.site.never_restart = True
        result = self.exercise('sensor-only')
        self.assertEqual(result['outcome'], 'rolled_back')
        self.assertEqual(result['business'], 'unverified')
        self.assertEqual(self.site.confirm_calls, 0)

    def test_blocked_then_recovered_records_distinct_evidence(self):
        result = self.exercise('demo-block')
        self.assertEqual(result['outcome'], 'exercise_verified')
        events = [e['event'] for e in result['timeline']]
        for name in ('router_pending', 'first_observed_stale', 'router_rolled_back',
                     'first_observed_recovery_reading', 'business_recovery_observed'):
            self.assertIn(name, events)
        self.assertEqual(self.site.confirm_calls, 0)
        status = trial.read_status(self.site, self.directory, IDENTIFIER)
        self.assertEqual(status['router_now']['state'], 'rolled_back')
        self.assertEqual(status['recorded_observations'], result)

    def test_rollback_without_business_recovery(self):
        self.site.never_recover = True
        result = self.exercise('demo-block')
        self.assertEqual(result['router']['state'], 'rolled_back')
        self.assertEqual(result['business'], 'unverified')
        self.assertGreaterEqual(self.site.now - self.site.started, 225)

    def test_blocked_candidate_that_does_not_block_is_not_a_successful_exercise(self):
        self.site.unexpected_flow = True
        result = self.exercise('demo-block')
        self.assertEqual(result['outcome'], 'rolled_back')
        self.assertIn('unexpected_flow_during_block', [e['event'] for e in result['timeline']])
        self.assertEqual(self.site.confirm_calls, 0)

    def test_existing_record_never_overwritten_by_new_start(self):
        trial.Journal(self.directory, IDENTIFIER, 'demo-block')
        with self.assertRaises(FileExistsError):
            trial.Journal(self.directory, IDENTIFIER, 'sensor-only')

    def test_stale_with_broker_also_down_is_insufficient_fault_evidence(self):
        original = self.site.sample
        def broker_also_down():
            sample = original()
            if sample['stale']:
                sample['services_healthy'] = False
            return sample
        self.site.sample = broker_also_down
        result = self.exercise('demo-block')
        self.assertEqual(result['business'], 'verified')
        self.assertEqual(result['outcome'], 'rolled_back')

    def test_already_stale_post_apply_snapshot_still_identifies_old_session(self):
        original = self.site.sample
        def already_stale():
            sample = original()
            if self.site.started == self.site.now:
                sample.update(healthy=False, stale=True)
            return sample
        self.site.sample = already_stale
        result = self.exercise('demo-block')
        self.assertEqual(result['outcome'], 'exercise_verified')
        anchor = next(e for e in result['timeline'] if e['event'] == 'post_apply_anchor')
        self.assertTrue(anchor['sample']['stale'])

    def test_query_keeps_local_record_when_connection_cannot_be_created(self):
        journal = trial.Journal(self.directory, IDENTIFIER, 'sensor-only')
        transport = types.SimpleNamespace(ServiceRelay=mock.Mock(side_effect=OSError('private text')))
        module = (trial.__package__ + '.' if trial.__package__ else '') + 'release_transport'
        with mock.patch.dict('sys.modules', {module: transport}), mock.patch.object(trial, 'EVIDENCE', self.directory):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(trial.main(['status', IDENTIFIER]), 1)
        result = json.loads(output.getvalue())
        self.assertIsNone(result['router_now'])
        self.assertEqual(result['recorded_observations'], journal.data)
        self.assertNotIn('private text', output.getvalue())

    def test_late_positive_pair_cannot_confirm(self):
        original = self.site.sample
        def delayed():
            sample = original()
            if self.site.started is not None and sample['boot_id'] == NEW and sample['seq'] >= 2:
                self.site.now = max(self.site.now, self.site.started + 180)
            return sample
        self.site.sample = delayed
        result = self.exercise('sensor-only')
        self.assertEqual(result['router']['state'], 'rolled_back')
        self.assertEqual(self.site.confirm_calls, 0)

    def test_pending_result_before_restoration_does_not_misattribute_recovered_sample(self):
        original = self.site.sample
        def observe_boundary():
            # First positive sample is a transient uncorroborated reading. The
            # next HTTP read completes after the local router watchdog fires.
            if self.site.started is not None and 176 <= self.site.now - self.site.started < 180:
                report = original()
                if self.site.now - self.site.started == 178:
                    self.site.now += 2
                report.update(healthy=True, stale=False, boot_id=NEW, seq=self.site.now)
                return report
            return original()
        self.site.sample = observe_boundary
        result = self.exercise('demo-block')
        self.assertNotIn('unexpected_flow_during_block', [e['event'] for e in result['timeline']])
        self.assertEqual(result['outcome'], 'exercise_verified')


class TransportTests(unittest.TestCase):
    def test_http_wrong_source_and_invalid_or_unhealthy_data(self):
        snapshot = {'source_ip': trial.probes.CLOUD_IP, 'status': 200, 'connected': True,
                    'data': {'device_id': 'cabinet-01', 'demo_mode': True, 'seq': 1,
                             'boot_id': NEW, 'broker_connected': True, 'storage_state': 'healthy',
                             'data_status': 'online', 'last_seen_at': EPOCH.isoformat()}}
        self.assertTrue(trial.public_sample(snapshot)['healthy'])
        self.assertIsNone(trial.public_sample(dict(snapshot, source_ip='127.0.0.1')))
        snapshot['data']['seq'] = True
        self.assertIsNone(trial.public_sample(snapshot))
        snapshot['data'].update(seq=1, storage_state='unhealthy')
        self.assertFalse(trial.public_sample(snapshot)['healthy'])

    def test_candidates_and_ids_validated_before_connecting(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            trial.arguments(['start', 'demo-block'])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            trial.arguments(['status', '../../secret'])
        self.assertTrue(trial.arguments(['start', 'demo-block', '--exercise']).exercise)
        self.assertEqual(trial.arguments(['status', IDENTIFIER]).id, IDENTIFIER)

    def test_router_returns_only_matching_id_and_redacted_fields(self):
        class Relay:
            def run(self, command, **kwargs):
                self.command = command
                return 0, json.dumps({'id': IDENTIFIER, 'state': 'pending', 'candidate': 'sensor-only',
                                     'applied_at': EPOCH.isoformat(), 'restored_at': 'garbage',
                                     'private_output': 'do not retain'})
        relay = Relay()
        remote = trial.Guangzhou(relay)
        self.assertIsNone(remote.router('status', '1' * 32))
        result = remote.router('status', IDENTIFIER)
        self.assertIsNone(result['restored_at'])
        self.assertNotIn('private_output', result)
        self.assertEqual(relay.command, 'sudo -n /usr/local/libexec/warehouse-firewall-trial-relay status ' + IDENTIFIER)
        with self.assertRaises(ValueError):
            remote.router('start', IDENTIFIER, '--unexpected')


if __name__ == '__main__':
    unittest.main()
