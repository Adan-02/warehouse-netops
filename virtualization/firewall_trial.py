"""Run and observe a single confirmed firewall change from Guangzhou."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import time

if __package__:
    from . import probes
else:
    import probes

EVIDENCE = Path(__file__).resolve().parents[1] / 'evidence'
CANDIDATES = ('sensor-only', 'demo-block')
STATES = ('unchanged', 'pending', 'confirmed', 'rolled_back', 'recovery_failed', 'unknown')
ID = re.compile(r'[0-9a-f]{32}')
FIELDS = ('device_id', 'demo_mode', 'broker_connected', 'data_status',
          'storage_state', 'boot_id', 'seq', 'last_seen_at')
POLL_SECONDS = 2
TRIAL_SECONDS = 180
RESTORE_GRACE = 30
RECOVERY_SECONDS = 45


def utc():
    return datetime.now(timezone.utc).isoformat()


def timestamp(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return stamp.astimezone(timezone.utc).isoformat() if stamp.tzinfo else None
    except (ValueError, OverflowError):
        return None


def valid_id(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None


def trial_id(value):
    if not valid_id(value):
        raise argparse.ArgumentTypeError('expected a 32-character lowercase hex trial ID')
    return value


def public_sample(row):
    """Keep only fields that can participate in the confirmation decision."""
    if not isinstance(row, dict) or not probes.web_alive(row, probes.CLOUD_IP):
        return None
    data = row.get('data')
    if not isinstance(data, dict) or data.get('device_id') != 'cabinet-01' or data.get('demo_mode') is not True:
        return None
    seq = data.get('seq')
    if (not valid_id(data.get('boot_id')) or type(seq) is not int or not 1 <= seq <= 2**53-1
            or not timestamp(data.get('last_seen_at'))):
        return None
    state = data.get('data_status')
    services_healthy = data.get('storage_state') == 'healthy' and data.get('broker_connected') is True
    return {'boot_id': data['boot_id'], 'seq': seq, 'received_at': timestamp(data['last_seen_at']),
            'healthy': state == 'online' and services_healthy, 'stale': state == 'stale',
            'services_healthy': services_healthy}


def advancing(first, second):
    return bool(first and second and first['healthy'] and second['healthy']
                and first['boot_id'] == second['boot_id'] and first['seq'] < second['seq'])


class Guangzhou:
    def __init__(self, relay):
        self.relay = relay
        params = {'source_ip': probes.CLOUD_IP, 'service_ip': probes.SERVICE_IP,
                  'service_port': probes.SERVICE_PORT, 'public_fields': FIELDS, 'handshake': False}
        source = (probes.remote_sources('http_status') + '\n' + probes.probe_parameters(params)
                  + 'print(json.dumps(http_status(parameters)))\n')
        self.http_command = probes.encoded_python(source)

    def sample(self):
        try:
            code, out = self.relay.cloud_run(self.http_command, timeout=8, tail_limit=4096)
            return public_sample(json.loads(out)) if code == 0 else None
        except Exception:
            # No transport error text belongs in evidence or in the decision.
            return None

    def router(self, action, identifier, candidate=None):
        if action not in ('start', 'status', 'confirm') or not valid_id(identifier):
            raise ValueError('Invalid trial action or identifier')
        args = [action, identifier]
        if action == 'start':
            if candidate not in CANDIDATES:
                raise ValueError('Invalid firewall candidate')
            args.append(candidate)
        elif candidate is not None:
            raise ValueError('Unexpected candidate')
        try:
            code, out = self.relay.run('sudo -n /usr/local/libexec/warehouse-firewall-trial-relay '
                                       + ' '.join(args), timeout=15, tail_limit=4096)
            if code:
                return None
            row = json.loads(out)
            if not isinstance(row, dict) or row.get('id') != identifier or row.get('state') not in STATES:
                return None
            selected = row.get('candidate')
            if row['state'] != 'unknown' and selected not in CANDIDATES:
                return None
            return {'id': identifier, 'state': row['state'],
                    'candidate': selected if selected in CANDIDATES else None,
                    'verified_policy': selected if selected in CANDIDATES and row.get('verified_policy') == selected else None,
                    'applied_at': timestamp(row.get('applied_at')),
                    'restored_at': timestamp(row.get('restored_at'))}
        except Exception:
            return None


def record_path(directory, identifier):
    if not valid_id(identifier):
        raise ValueError('Invalid trial ID')
    return directory / ('firewall-trial-' + identifier + '.local.json')


class Journal:
    def __init__(self, directory, identifier, candidate):
        self.path = record_path(directory, identifier)
        directory.mkdir(parents=True, exist_ok=True)
        self.data = {'id': identifier, 'candidate': candidate, 'outcome': 'running',
                     'router': None, 'business': 'unverified',
                     'timestamps': {'observed_at': 'time observed by operator, UTC',
                                    'router_applied_at': 'router clock, rule reload completed',
                                    'router_restored_at': 'router clock, configuration restored',
                                    'received_at': 'service clock, dashboard receipt timestamp of committed reading'},
                     'timeline': []}
        # Reserve the ID before any remote action, including on interrupted runs.
        with self.path.open('x', encoding='utf-8') as stream:
            json.dump(self.data, stream)

    def event(self, event, **details):
        self.data['timeline'].append({'event': event, 'observed_at': utc(), **details})
        temporary = self.path.with_suffix('.part')
        with temporary.open('w', encoding='utf-8') as stream:
            json.dump(self.data, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.path)

    def router(self, row):
        if row and row != self.data['router']:
            self.data['router'] = row
            self.event('router_' + row['state'], router_applied_at=row['applied_at'],
                       router_restored_at=row['restored_at'])

    def finish(self, outcome, business):
        self.data.update(outcome=outcome, business=business)
        self.event('observation_finished')
        return self.data


class Operator:
    def __init__(self, remote, *, clock=time.monotonic, sleep=time.sleep, notify=None):
        self.remote = remote
        self.clock = clock
        self.sleep = sleep
        self.notify = notify if notify is not None else lambda message: print(message, flush=True)

    def preflight(self):
        first = None
        deadline = self.clock() + 25
        while self.clock() < deadline:
            sample = self.remote.sample()
            if advancing(first, sample):
                return {'ready': True, 'first': first, 'latest': sample}
            first = sample
            self.sleep(POLL_SECONDS)
        return {'ready': False, 'reason': 'no_advancing_healthy_guangzhou_reads'}

    def start(self, journal):
        identifier, candidate = journal.data['id'], journal.data['candidate']
        self.notify('Trial ID ' + identifier + '  |  status ' + identifier)
        baseline = self.preflight()
        journal.event('preflight', **baseline)
        if not baseline['ready']:
            return journal.finish('preflight_failed', 'unverified')
        # The router is the deadline authority. Our earlier, monotonic deadline
        # prevents issuing a late confirm even when the start reply was delayed.
        deadline = self.clock() + TRIAL_SECONDS
        journal.event('start_requested')
        row = self.remote.router('start', identifier, candidate)
        if row is None:
            journal.event('start_reply_unavailable')
        anchor = first_new = None
        stale_seen = stale_with_services = confirm_sent = unexpected_flow = False
        old_boots = {baseline['latest']['boot_id']}
        while self.clock() < deadline + RESTORE_GRACE:
            if row and row['state'] != 'unknown' and row['candidate'] != candidate:
                return journal.finish('transaction_mismatch', 'unverified')
            journal.router(row)
            state = row['state'] if row else None
            if state == 'recovery_failed':
                return journal.finish('router_recovery_failed', 'unverified')
            if state in ('pending', 'confirmed', 'unchanged') and row.get('verified_policy') != candidate:
                # Older scripts reported reload success even if UCI never saved the edit.
                self.notify('路由器未提供规则核验记录。不会发出确认，请按原 ID 查询自动回退。')
                return journal.finish('policy_unverified', 'unverified')
            if state == 'unchanged':
                return journal.finish('unchanged', 'unverified')
            if state == 'confirmed':
                if confirm_sent and candidate == 'sensor-only' and row['applied_at']:
                    return journal.finish('confirmed', 'verified')
                return journal.finish('unexpected_confirmation', 'unverified')
            if state == 'rolled_back':
                demonstrated = stale_with_services and row.get('verified_policy') == candidate
                return self.after_rollback(journal, old_boots, demonstrated, unexpected_flow)
            if state == 'pending' and row['applied_at']:
                sample = self.remote.sample()
                if sample and sample['stale'] and not stale_seen:
                    stale_seen = True
                    journal.event('first_observed_stale', sample=sample)
                    self.notify('已从广州观察到采样过期，看板仍可访问。')
                if sample and sample['stale'] and sample['services_healthy'] and not stale_with_services:
                    stale_with_services = True
                    journal.event('stale_with_healthy_subscription_and_storage', sample=sample)
                # The last committed boot ID is a useful anchor even if the
                # first post-change HTTP response already reports stale data.
                if anchor is None and sample and self.clock() < deadline:
                    anchor = sample
                    old_boots.add(anchor['boot_id'])
                    journal.event('post_apply_anchor', sample=anchor)
                    self.notify('规则试用中。现在请在 IoT 虚拟机重启一次 warehouse-sensor-sim，观察办公区看板。')
                elif anchor:
                    if sample and sample['healthy'] and sample['boot_id'] not in old_boots:
                        if advancing(first_new, sample):
                            if candidate == 'demo-block' and not unexpected_flow and self.clock() < deadline:
                                checked = self.remote.router('status', identifier)
                                if (checked and checked['state'] == 'pending' and checked['candidate'] == candidate
                                        and checked['applied_at'] == row['applied_at'] and self.clock() < deadline):
                                    unexpected_flow = True
                                    journal.event('unexpected_flow_during_block', first=first_new, latest=sample)
                            if candidate == 'sensor-only' and not confirm_sent and self.clock() < deadline:
                                confirm_sent = True
                                journal.event('confirm_requested', first=first_new, latest=sample)
                                row = self.remote.router('confirm', identifier)
                                if row is None:
                                    journal.event('confirm_reply_unavailable')
                                # From here use only status, even if the ACK was lost.
                                if row:
                                    continue
                        first_new = sample
                    else:
                        first_new = None
            self.sleep(POLL_SECONDS)
            row = self.remote.router('status', identifier)
        return journal.finish('router_outcome_unverified', 'unverified')

    def after_rollback(self, journal, old_boots, stale_with_services, unexpected_flow):
        self.notify('路由器已报告回退，正在核对广州能读到的新入库记录。')
        deadline = self.clock() + RECOVERY_SECONDS
        first = None
        while self.clock() < deadline:
            sample = self.remote.sample()
            if sample and sample['healthy'] and sample['boot_id'] not in old_boots:
                if not first or first['boot_id'] != sample['boot_id']:
                    journal.event('first_observed_recovery_reading', sample=sample)
                if advancing(first, sample):
                    journal.event('business_recovery_observed', first=first, latest=sample)
                    if journal.data['candidate'] == 'demo-block' and stale_with_services and not unexpected_flow:
                        return journal.finish('exercise_verified', 'verified')
                    return journal.finish('rolled_back', 'verified')
                first = sample
            else:
                first = None
            self.sleep(POLL_SECONDS)
        return journal.finish('rolled_back', 'unverified')


def read_status(remote, directory, identifier):
    row = remote.router('status', identifier) if remote else None
    path = record_path(directory, identifier)
    try:
        with path.open(encoding='utf-8') as stream:
            evidence = json.load(stream)
    except FileNotFoundError:
        evidence = None
    return {'id': identifier, 'router_now': row, 'recorded_observations': evidence}


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('preflight', help='read-only check for advancing warehouse samples')
    start = actions.add_parser('start', help='start a 180-second trial and observe it')
    start.add_argument('candidate', choices=CANDIDATES)
    start.add_argument('--exercise', action='store_true', help='enable the demo-block candidate')
    status = actions.add_parser('status', help='show router state and previously saved observations')
    status.add_argument('id', type=trial_id)
    args = parser.parse_args(argv)
    if args.action == 'start' and args.candidate == 'demo-block' and not args.exercise:
        parser.error('demo-block requires --exercise')
    return args


def main(argv=None):
    args = arguments(argv)
    if __package__:
        from .release_transport import ServiceRelay
    else:
        from release_transport import ServiceRelay
    journal = None
    try:
        with ServiceRelay() as relay:
            remote = Guangzhou(relay)
            operator = Operator(remote)
            if args.action == 'preflight':
                report = operator.preflight()
                success = report['ready']
            elif args.action == 'status':
                report = read_status(remote, EVIDENCE, args.id)
                success = report['router_now'] is not None
            else:
                journal = Journal(EVIDENCE, secrets.token_hex(16), args.candidate)
                report = operator.start(journal)
                success = report['outcome'] in ('confirmed', 'exercise_verified')
        print(json.dumps(report, indent=2))
        return 0 if success else 1
    except KeyboardInterrupt:
        if journal:
            journal.finish('observation_interrupted', 'unverified')
            print('Observation interrupted. Query status ' + journal.data['id'] + '.', flush=True)
        return 130
    except Exception as error:
        # Remote exception text may contain login details; report only the class.
        if args.action == 'status':
            try:
                report = read_status(None, EVIDENCE, args.id)
            except (ValueError, OSError):
                report = {'id': args.id, 'router_now': None, 'recorded_observations': None}
            report['error_type'] = type(error).__name__
        else:
            report = {'error_type': type(error).__name__, 'id': journal.data['id'] if journal else None}
        print(json.dumps(report, indent=2))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
