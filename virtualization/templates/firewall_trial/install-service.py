"""Run on the service VM as root. Stdin contains this code; arguments are public."""
import base64
import fcntl
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

PRIVATE = Path('/var/lib/warehouse-firewall-trial-relay')
BRIDGE = Path('/usr/local/libexec/warehouse-firewall-trial-relay')
OWNER = b'warehouse-firewall-trial-relay-v1\n'


def atomic_write(path, data, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        name = out.name
        try:
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), mode)
            os.fsync(out.fileno())
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)


def private_regular(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('Expected a regular private file')
    info = path.stat()
    if info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError('Private file ownership or permissions changed')


def install(host_key, bridge):
    os.umask(0o022)
    target = PRIVATE / 'relay'
    BRIDGE.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    os.umask(0o077)
    if os.path.lexists(BRIDGE) and (not BRIDGE.is_symlink() or os.readlink(BRIDGE) != str(target)):
        raise ValueError('Relay entry point is occupied')
    if not PRIVATE.exists():
        with tempfile.TemporaryDirectory(dir=PRIVATE.parent) as stage:
            initial = Path(stage) / 'owned'
            initial.mkdir(mode=0o700)
            (initial / '.owner').write_bytes(OWNER)
            try:
                initial.rename(PRIVATE)
            except OSError:
                if not PRIVATE.is_dir():
                    raise
    info = PRIVATE.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError('Foreign private directory')
    owner = PRIVATE / '.owner'
    private_regular(owner)
    if owner.read_bytes() != OWNER:
        raise ValueError('Private directory not owned by this installer')
    with owner.open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        known = PRIVATE / 'known_hosts'
        pin = ('192.168.30.1 ' + host_key + '\n').encode('ascii')
        if os.path.lexists(known):
            private_regular(known)
            if known.read_bytes() != pin:
                raise ValueError('Router host key changed')
        else:
            atomic_write(known, pin, 0o600)
        key = PRIVATE / 'ed25519'
        if not os.path.lexists(key):
            with tempfile.TemporaryDirectory(dir=PRIVATE) as stage:
                fresh = Path(stage) / 'key'
                subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C',
                                'warehouse-firewall-trial', '-f', str(fresh)], check=True)
                os.replace(fresh, key)
        private_regular(key)
        public = subprocess.check_output(['ssh-keygen', '-y', '-f', str(key)], stdin=subprocess.DEVNULL)
        if os.path.lexists(target):
            private_regular(target)
        atomic_write(target, bridge, 0o700)
        if not os.path.lexists(BRIDGE):
            BRIDGE.symlink_to(target)
        elif not BRIDGE.is_symlink() or os.readlink(BRIDGE) != str(target):
            raise ValueError('Relay entry point changed')
        print(' '.join(public.decode('ascii').split()[:2]))


if __name__ == '__main__':
    install(sys.argv[1], base64.b64decode(sys.argv[2], validate=True))
