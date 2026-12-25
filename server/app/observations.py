"""Consume small, receiver-stamped, read-only network observation snapshots."""
from datetime import datetime
import json
from pathlib import Path
import re
import stat
import time


class _SnapshotError(ValueError):
    """Only these fixed reason codes may be exposed to the dashboard."""


_PRIVATE_FIELD = re.compile(r'password|(?:private|api)[_ -]?key|token|secret|command|path|credential|authorization', re.I)


def _safe_evidence(value, depth=0):
    # Mirror the receiver's bounds here, since the dashboard mounts plain files.
    if depth > 6:
        return False
    if isinstance(value, dict):
        return len(value) <= 32 and all(
            len(key) <= 64 and not _PRIVATE_FIELD.search(key) and _safe_evidence(item, depth+1)
            for key, item in value.items())
    if isinstance(value, list):
        return len(value) <= 64 and all(_safe_evidence(item, depth+1) for item in value)
    if isinstance(value, str):
        return len(value) <= 1024 and 'PRIVATE KEY' not in value.upper()
    return True


def epoch(value):
    if not isinstance(value,str) or len(value)>64 or not value.isascii():
        raise ValueError('invalid observation time')
    parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('observation time needs timezone')
    return parsed.timestamp()


class ObservationReader:
    def __init__(self,directory=None,clock=time.time,ttl=35):
        self.directory=Path(directory) if directory else None
        self.clock=clock
        self.ttl=ttl
        self.started_at=clock()
        self.initial={}
        if self.directory:
            for name in ('local.json','remote.json'):
                try:
                    value=(self.directory/name).lstat()
                    self.initial[name]=(value.st_mtime_ns,value.st_size,value.st_ino)
                except OSError:
                    pass

    @staticmethod
    def unknown(source,reason):
        return {'state':'unknown','source':source,'observed_at':None,'evidence':{'reason':reason}}

    def _component(self, row, observer, received_at, received, now):
        if not isinstance(row, dict) or row.get('state') not in ('healthy', 'unhealthy', 'unknown'):
            return self.unknown(observer, 'component_unavailable')
        try:
            observed = epoch(row.get('observed_at'))
            evidence = row.get('evidence', {})
            if (observed > received+5 or now-observed > self.ttl
                    or not isinstance(evidence, dict) or not _safe_evidence(evidence)):
                raise ValueError('invalid observation')
            # Reject non-finite numbers and unpaired surrogates before Flask serializes all rows.
            json.dumps(evidence, ensure_ascii=False, allow_nan=False).encode('utf-8')
        except (ValueError, TypeError, OverflowError, RecursionError, OSError):
            return self.unknown(observer, 'component_expired_or_invalid')
        return {'state':row['state'], 'source':observer, 'observed_at':row['observed_at'],
                'received_at':received_at, 'evidence':evidence}

    def read(self):
        result={key:self.unknown(source,'observation_unavailable') for key,source in
                (('wan','site'),('wireguard','site'),('remote_http','guangzhou'),('remote_wireguard','guangzhou'))}
        if not self.directory:
            return result
        for filename,observer,allowed in (('local.json','site',('wan','wireguard')),
                                         ('remote.json','guangzhou',('remote_http','wireguard'))):
            try:
                target=self.directory/filename
                info=target.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_size>32768:
                    raise _SnapshotError('unsafe_snapshot_file')
                if self.initial.get(filename)==(info.st_mtime_ns,info.st_size,info.st_ino):
                    raise _SnapshotError('awaiting_post_start_observation')
                now=self.clock()
                if not 0 <= now-info.st_mtime <= self.ttl:
                    raise _SnapshotError('snapshot_expired')
                with target.open('r',encoding='utf-8') as stream:
                    payload=stream.read(32769)
                if len(payload.encode('utf-8'))>32768:
                    raise _SnapshotError('snapshot_too_large')
                value=json.loads(payload)
                if not isinstance(value,dict) or value.get('schema_version')!=1 or value.get('observer_id')!=observer:
                    raise _SnapshotError('unexpected_observer')
                received=epoch(value.get('received_at'))
                if not 0 <= now-received <= self.ttl:
                    raise _SnapshotError('snapshot_expired')
                components=value.get('components')
                if not isinstance(components,dict) or set(components)-set(allowed):
                    raise _SnapshotError('invalid_components')
                for key in allowed:
                    destination='remote_wireguard' if observer=='guangzhou' and key=='wireguard' else key
                    result[destination]=self._component(components.get(key), observer, value['received_at'], received, now)
            except (OSError,ValueError,TypeError,OverflowError,RecursionError) as error:
                reason=error.args[0] if isinstance(error,_SnapshotError) else 'invalid_or_unavailable_snapshot'
                for key in allowed:
                    destination='remote_wireguard' if observer=='guangzhou' and key=='wireguard' else key
                    result[destination]=self.unknown(observer,reason)
        return result
