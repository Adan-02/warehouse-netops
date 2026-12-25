"""Collect public result references and check protected services, read-only."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import re
import subprocess

if __package__:
    from .runtime import PROJECT, PRIVATE, load_paths
    from .live_health import observe
else:
    from runtime import PROJECT, PRIVATE, load_paths
    from live_health import observe


HISTORY = ('virtual-matrix', 'virtual-paths', 'virtual-remote', 'virtual-wan-disconnect',
           'virtual-broker-stop', 'virtual-wan-policy')
VM_ROLES = ('router', 'service', 'iot', 'office')


def read_report(path):
    """Read and hash the same bytes. An unreadable report affects only this row."""
    ref = {'file': 'evidence/' + path.name, 'passed': False}
    try:
        raw = path.read_bytes()
        ref['report_sha256'] = hashlib.sha256(raw).hexdigest()
        value = json.loads(raw.decode('utf-8-sig'))
        if not isinstance(value, dict) or type(value.get('passed')) is not bool:
            raise ValueError
        passed = value['passed']
        status = value.get('status', 'passed' if passed else 'failed')
        if status not in ('passed', 'failed', 'inconclusive', 'unknown') or (status == 'passed') != passed:
            raise ValueError
        revision = value.get('version', value.get('git_commit', 'unrecorded_legacy_version'))
        if not isinstance(revision, str) or not re.fullmatch(r'[a-zA-Z0-9._+-]{1,128}', revision):
            raise ValueError
        observed = value.get('observed_at')
        if observed is not None and (not isinstance(observed, str) or not observed.isascii()
                                     or datetime.fromisoformat(observed).tzinfo is None):
            raise ValueError
        restoration = value.get('restoration')
        if restoration is not None:
            fields = ('required', 'attempted', 'verified')
            if not isinstance(restoration, dict) or any(type(restoration.get(k)) is not bool for k in fields):
                raise ValueError
            # Keep public flags only, never diagnostic payloads from the original file.
            restoration = {k: restoration[k] for k in fields}
            if passed and restoration['required'] and not all(restoration.values()):
                raise ValueError
        return {**ref, 'passed': passed, 'status': status, 'observed_at': observed,
                'restoration': restoration, 'version': revision}
    except FileNotFoundError:
        return {**ref, 'status': 'missing'}
    except OSError:
        return {**ref, 'status': 'unavailable'}
    except (ValueError, RecursionError):
        return {**ref, 'status': 'invalid'}


def summarize_acceptance(reports):
    """Summarize the recorded acceptance results."""
    values=list(reports.values())
    return {'state':'passed' if values and all(row.get('passed') is True for row in values) else 'incomplete',
        'reports':reports,'is_live_health':False}


def history():
    return summarize_acceptance({name: read_report(PROJECT / 'evidence' / (name + '.json')) for name in HISTORY})


def cloud_module():
    if __package__:
        from . import cloud_connection
    else:
        import cloud_connection
    return cloud_connection


def live_observation():
    # LabSession needs the actual Console class to acquire its operation lock.
    if __package__:
        from .console import Console
    else:
        from console import Console
    return observe(Console, cloud_module().connect_guangzhou)


def combined_state(acceptance, live, protected=True, *, vms_running=True, host_state='healthy'):
    if protected is False or vms_running is False or 'unhealthy' in (live.get('state'), host_state):
        return 'unhealthy'
    if protected is not True or vms_running is not True or live.get('state') != 'healthy':
        return 'unknown'
    if acceptance.get('state') != 'passed' or host_state != 'healthy':
        return 'incomplete'
    return 'healthy'


def running_vms():
    paths = load_paths()
    result = subprocess.run([str(paths.vmrun), 'list'], capture_output=True, text=True, check=True, timeout=15)
    active = {line.strip().casefold() for line in result.stdout.splitlines()[1:]}
    return {role: str(paths.vms / role / (role + '.vmx')).casefold() in active for role in VM_ROLES}


def host_container(name):
    result = subprocess.run(['docker', 'inspect', '--format',
        '{{json .State.Health.Status}} {{json .HostConfig.PortBindings}}', name],
        capture_output=True, text=True, check=True, timeout=15)
    health, bindings = map(json.loads, result.stdout.strip().split(' ', 1))
    loopback = isinstance(bindings, dict) and bool(bindings) and all(
        isinstance(rows, list) and rows and all(isinstance(row, dict) and row.get('HostIp') == '127.0.0.1'
                                               for row in rows) for rows in bindings.values())
    return {'health': health, 'port_bindings': bindings,
            'state': 'healthy' if health == 'healthy' and loopback else 'unhealthy'}


def protected_unchanged():
    baseline = json.loads((PRIVATE / 'guangzhou-before.json').read_text(encoding='utf-8'))
    if not isinstance(baseline, dict) or not baseline:
        raise ValueError
    cloud = cloud_module()
    with closing(cloud.connect_guangzhou()) as client:
        return cloud.audit(client) == baseline


def collect():
    errors = {}

    def probe(name, operation, fallback=None):
        # A failed external dependency must not erase unrelated observations.
        try:
            return operation()
        except Exception as error:
            errors[name] = type(error).__name__
            return fallback

    acceptance = history()
    vms = probe('owned_vms_running', running_vms, dict.fromkeys(VM_ROLES))
    host_containers = {}
    for role in ('broker', 'dashboard'):
        name = 'warehouse-netops-' + role + '-1'
        host_containers[name] = probe(name, lambda: host_container(name),
            {'state': 'unknown', 'health': None, 'port_bindings': None})
    states = {row['state'] for row in host_containers.values()}
    host_state = 'unhealthy' if 'unhealthy' in states else 'unknown' if 'unknown' in states else 'healthy'
    protected = probe('guangzhou_protected_baseline', protected_unchanged)
    live = probe('live_health', live_observation, {'state': 'unknown', 'components': {}})
    state = combined_state(acceptance, live, protected, host_state=host_state,
                           vms_running=None if None in vms.values() else all(vms.values()))
    revision = probe('collector_git_commit', lambda: subprocess.run(['git', 'rev-parse', 'HEAD'],
        cwd=PROJECT, capture_output=True, text=True, check=True, timeout=10).stdout.strip())
    return {'observed_at':datetime.now(timezone.utc).isoformat(),
        'scope':'Windows, VMware and Guangzhou',
        'passed':state=='healthy','historical_acceptance_passed':acceptance['state']=='passed',
        'status':'passed' if state=='healthy' else state,
        'last_acceptance':acceptance,'live_health':live,'collector_git_commit':revision,
        'reports':acceptance['reports'],'owned_vms_running':vms,'original_host_containers':host_containers,
        'original_host_containers_state':host_state,'probe_errors':errors,
        'guangzhou_protected_baseline_unchanged':protected,'us_accessed_or_changed':False,
        'operator_guide':'docs/demo-runbook.md'}


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--history', action='store_true', help='Summarize local acceptance reports')
    if parser.parse_args(argv).history:
        acceptance = history()
        print(json.dumps(acceptance, ensure_ascii=False, indent=2))
        return 0 if acceptance['state'] == 'passed' else 2
    report = collect()
    target = PROJECT/'evidence/virtual-verification.json'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    host_state = report['original_host_containers_state']
    print(json.dumps({'status':report['status'],'last_acceptance':report['last_acceptance']['state'],
        'live_health':report['live_health']['state'],
        'guangzhou_protected_baseline_unchanged':report['guangzhou_protected_baseline_unchanged'],
        'original_host_containers_state':host_state,
        'original_host_containers_healthy_and_loopback':None if host_state=='unknown' else host_state=='healthy',
        'evidence':str(target)},ensure_ascii=False))
    return 0 if report['passed'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
