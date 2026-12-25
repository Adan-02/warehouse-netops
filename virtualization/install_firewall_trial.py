"""Provision the single-warehouse firewall trial using existing pinned transports."""
from __future__ import annotations

import argparse
import base64
import io
import json
from pathlib import Path
import secrets
import shlex
import tarfile

try:
    from .install_observers import public_key, router_host_key
except ImportError:
    from install_observers import public_key, router_host_key


PROJECT = Path(__file__).resolve().parents[1]
TEMPLATES = PROJECT / 'virtualization/templates/firewall_trial'
BRIDGE = '/usr/local/libexec/warehouse-firewall-trial-relay'
CHECK_ID = '0' * 32


def router_bundle(service_public_key):
    files = {
        'transaction.sh': (PROJECT / 'router/trial/transaction.sh').read_bytes(),
        'boot-recover': (PROJECT / 'router/trial/boot-recover').read_bytes(),
        'router-command.sh': (TEMPLATES / 'router-command.sh').read_bytes(),
        'install-router.sh': (TEMPLATES / 'install-router.sh').read_bytes(),
        'service.pub': (public_key(service_public_key) + '\n').encode('ascii'),
    }
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w:gz') as archive:
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            member.size, member.mode = len(data), 0o600
            archive.addfile(member, io.BytesIO(data))
    return output.getvalue()


def check(relay):
    # A read-only round trip tests the pinned SSH path and actual restricted key.
    result = checked_service(relay, 'sudo -n ' + BRIDGE + ' status ' + CHECK_ID)
    row = json.loads(result)
    if row.get('id') != CHECK_ID or row.get('state') not in (
        'unknown', 'pending', 'unchanged', 'confirmed', 'rolled_back', 'recovery_failed'
    ):
        raise RuntimeError('Restricted router status returned an unexpected result')
    return {'remote_status_verified': True}


def checked_service(relay, command, **kwargs):
    code, result = relay.run(command, timeout=30, **kwargs)
    if code:
        raise RuntimeError(f'Service installation or status failed (exit {code})')
    return result.strip()


def install(relay):
    try:
        from .cloud_connection import audit
        from .console import Console
        from .console_files import upload
    except ImportError:
        from cloud_connection import audit
        from console import Console
        from console_files import upload
    before = audit(relay.client)
    with Console('router') as console:
        output = console.command("dropbearkey -y -f /etc/dropbear/dropbear_ed25519_host_key | sed -n '/^ssh-ed25519 /p'")
        if output['exit_code']:
            raise RuntimeError('Router COM1 host key unavailable')
        pin = router_host_key(output['output'])
        if console.command('test ! -e /etc/warehouse-firewall-trial/pending')['exit_code']:
            raise RuntimeError('A firewall trial is pending')
        bridge = base64.b64encode((TEMPLATES / 'service-relay.sh').read_bytes()).decode('ascii')
        command = shlex.join(['sudo', '-n', '/usr/bin/python3', '-', pin, bridge])
        public = checked_service(relay, command, input_data=(TEMPLATES / 'install-service.py').read_bytes())
        data = router_bundle(public)
        # Only this invocation can create its root-owned scratch directory.
        stage = '/root/warehouse-firewall-trial-upload-' + secrets.token_hex(6)
        if console.command('umask 077 && mkdir ' + stage)['exit_code']:
            raise RuntimeError('Could not reserve COM1 install directory')
        try:
            upload(console, stage + '/installer.tgz', data)
            run = console.command('cd ' + stage + ' && tar xzf installer.tgz && sh install-router.sh', timeout=45)
            if run['exit_code']:
                # Fixed diagnostics are useful; avoid dumping console text or keys.
                reasons = ('A firewall trial is pending', 'Conflicting trial key', 'Refusing to overwrite an unmanaged file',
                           'Boot recovery is disabled', 'Local watchdog did not start', 'Foreign installer directory')
                reason = next((msg for msg in reasons if msg in run['output']), 'inspect the isolated router console')
                raise RuntimeError('Router trial installer failed: ' + reason)
        finally:
            # COM1 is an interactive shell; cd away before removing its directory.
            clean = ('cd / && (cd ' + stage + ' && rm -f installer.tgz transaction.sh boot-recover '
                     'router-command.sh install-router.sh service.pub) && rmdir ' + stage)
            if console.command(clean)['exit_code']:
                raise RuntimeError('Could not clean this COM1 installation stage')
    result = check(relay)
    if audit(relay.client) != before:
        raise RuntimeError('Protected Guangzhou baseline changed during installation')
    return {'installed': True, 'guangzhou_baseline_unchanged': True, **result}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('install', 'check'))
    args = parser.parse_args(argv)
    try:
        from .release_transport import ServiceRelay
    except ImportError:
        from release_transport import ServiceRelay
    with ServiceRelay() as relay:
        print(json.dumps(install(relay) if args.action == 'install' else check(relay)))


if __name__ == '__main__':
    main()
