"""The fixed, isolated warehouse topology; not a generic target selector."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from app.network_plan import (ADDRESSES, CLOUD_IP, DASHBOARD_PORT as SERVICE_PORT, GATEWAYS,
                              POLICY as ACCESS, ROUTER_VPN_IP, ROUTER_WAN_IP, SERVICE_IP, SERVICES)

PORTS = tuple(sorted(SERVICES))
# Only these clients have an on-site serial console.
POLICY = {role: ACCESS[role] for role in ("office", "iot")}

OFFICE_IP = ADDRESSES['office']
STACK = "cd /opt/warehouse-netops/server && sudo -n docker compose --project-name warehouse-netops "
PUBLIC_FIELDS = (
    "device_id", "broker_connected", "data_status", "demo_mode", "seq",
    "boot_id", "storage_state", "scene", "instance_id",
    "temperature_c", "humidity_pct", "age_seconds", "offline_after_seconds", "last_seen_at",
)

STAGING_ADDRESSES={'service':'192.168.200.60','iot':'192.168.200.61','office':'192.168.200.62'}
NAT_GATEWAY='192.168.200.1'
MANAGEMENT_IP='10.77.0.1'
MANAGEMENT_USER='qqops'
MACS={
    'router':['00:50:56:21:10:01','00:50:56:21:10:02','00:50:56:21:10:03','00:50:56:21:10:04'],
    'service':['00:50:56:21:20:01'],
    'iot':['00:50:56:21:20:02'],
    'office':['00:50:56:21:20:03'],
}
