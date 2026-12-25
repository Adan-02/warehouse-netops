import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import install_firewall_trial as installer


class InstallerTests(unittest.TestCase):
    def test_router_bundle_has_only_code_and_public_identity(self):
        key = 'ssh-ed25519 ' + 'A' * 68
        with tarfile.open(fileobj=io.BytesIO(installer.router_bundle(key))) as bundle:
            self.assertEqual(set(bundle.getnames()), {
                'transaction.sh', 'boot-recover', 'router-command.sh', 'install-router.sh', 'service.pub'
            })
            self.assertEqual(bundle.extractfile('service.pub').read(), (key + '\n').encode())
        with self.assertRaises(ValueError):
            installer.router_bundle(key + '\nextra')

    def test_check_only_calls_restricted_status_and_verifies_id(self):
        relay = mock.Mock()
        row = {'id': installer.CHECK_ID, 'state': 'unknown'}
        relay.run.return_value = 0, json.dumps(row)
        self.assertEqual(installer.check(relay), {'remote_status_verified': True})
        relay.run.assert_called_once_with(
            'sudo -n ' + installer.BRIDGE + ' status ' + installer.CHECK_ID, timeout=30)
        relay.cloud_run.assert_not_called()
        row['id'] = 'wrong'
        relay.run.return_value = 0, json.dumps(row)
        with self.assertRaises(RuntimeError):
            installer.check(relay)

    @unittest.skipUnless(os.name == 'posix', 'uses the deployed POSIX shell')
    def test_router_command_restricts_source_and_request(self):
        guard = (installer.TEMPLATES / 'router-command.sh').read_text()
        guard = guard.replace('exec /usr/libexec/warehouse-firewall-trial', 'exec /bin/echo')
        ident = 'a123' * 8
        src = '192.168.30.10 50000 192.168.30.1 22'
        def call(request, connection=src):
            return subprocess.run(['sh', '-c', guard], capture_output=True, text=True,
                                  env={'SSH_ORIGINAL_COMMAND': request, 'SSH_CONNECTION': connection})
        for request in ('status ' + ident, 'confirm ' + ident,
                        'start ' + ident + ' demo-block', 'start ' + ident + ' sensor-only'):
            result = call(request)
            self.assertEqual((result.returncode, result.stdout.strip()), (0, request))
        for request in ('boot-recover', 'watch', 'expire', 'status *', 'status ' + 'z' * 32,
                        'status ' + ident + ';id', 'status  ' + ident, 'start ' + ident + ' other'):
            self.assertNotEqual(call(request).returncode, 0)
        self.assertNotEqual(call('status ' + ident, src.replace('30.10 ', '30.11 ')).returncode, 0)

    @unittest.skipUnless(os.name == 'posix' and shutil.which('flock'), 'uses the deployed shell and flock')
    def test_router_install_refuses_pending_foreign_key_and_edited_program(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in ('etc/dropbear', 'etc/init.d', 'etc/rc.d', 'etc/warehouse-firewall-trial',
                             'var/lock', 'usr/libexec', 'bin'):
                (root / relative).mkdir(parents=True, exist_ok=True)
            source = (installer.TEMPLATES / 'install-router.sh').read_text()
            for path in ('/etc/', '/var/lock/', '/usr/libexec'):
                source = source.replace(path, str(root) + path)
            source = source.replace('PATH=/usr/sbin:', 'PATH=' + str(root / 'bin') + ':/usr/sbin:')
            (root / 'setup.sh').write_text(source)
            for name, contents in {
                'id': 'echo 0', 'uci': ':', 'fw4': ':', 'nft': 'exit 1', 'ubus': ':', 'jsonfilter': 'echo true'
            }.items():
                helper = root / 'bin' / name
                helper.write_text('#!/bin/sh\n' + contents + '\n')
                helper.chmod(0o700)
            for name in ('transaction.sh', 'router-command.sh', 'boot-recover'):
                (root / name).write_text('#!/bin/sh\nexit 0\n')
            public = 'ssh-ed25519 ' + 'A' * 68
            (root / 'service.pub').write_text(public + '\n')
            keys = root / 'etc/dropbear/authorized_keys'
            unrelated = 'ssh-ed25519 ' + 'B' * 68 + ' observer\n'
            keys.write_text(unrelated)

            def setup():
                return subprocess.run(['sh', 'setup.sh'], cwd=root, capture_output=True, text=True)

            pending = root / 'etc/warehouse-firewall-trial/pending'
            pending.touch()
            self.assertIn('is pending', setup().stderr)
            pending.unlink()
            keys.write_text(unrelated + public + ' unrestricted\n')
            self.assertIn('Conflicting trial key', setup().stderr)
            self.assertFalse((root / 'usr/libexec/warehouse-firewall-trial').exists())
            keys.write_text(unrelated)
            for _ in range(2):
                result = setup()
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(keys.read_text().startswith(unrelated))
            self.assertEqual(keys.read_text().count(public), 1)
            installed = root / 'usr/libexec/warehouse-firewall-trial'
            installed.write_text('changed locally\n')
            self.assertIn('unmanaged file', setup().stderr)
            self.assertEqual(installed.read_text(), 'changed locally\n')

    @unittest.skipUnless(os.name == 'posix' and getattr(os, 'geteuid', lambda: 1)() == 0
                         and shutil.which('ssh-keygen'), 'requires isolated Linux root with OpenSSH')
    def test_service_reinstall_reuses_key_checks_pin_and_foreign_bridge(self):
        spec = importlib.util.spec_from_file_location('trial_service_install', installer.TEMPLATES / 'install-service.py')
        service = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(service)
        old_umask = os.umask(0o022)
        self.addCleanup(os.umask, old_umask)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            service.PRIVATE = root / 'private'
            service.BRIDGE = root / 'libexec/relay'
            pin = 'ssh-ed25519 ' + 'A' * 68
            with mock.patch('builtins.print') as printed:
                service.install(pin, b'program 1')
                public = printed.call_args
                service.install(pin, b'program 2')
                self.assertEqual(public, printed.call_args)
                self.assertEqual(service.BRIDGE.read_bytes(), b'program 2')
                with self.assertRaisesRegex(ValueError, 'host key changed'):
                    service.install('different pin', b'program 3')
                self.assertEqual(service.BRIDGE.read_bytes(), b'program 2')
                service.BRIDGE.unlink()
                service.BRIDGE.write_bytes(b'foreign')
                with self.assertRaisesRegex(ValueError, 'occupied'):
                    service.install(pin, b'program 3')
                self.assertEqual(service.BRIDGE.read_bytes(), b'foreign')


if __name__ == '__main__':
    unittest.main()
