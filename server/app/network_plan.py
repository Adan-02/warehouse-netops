"""IPv4 network plan shared by the dashboard and acceptance tools."""

SUBNETS = {"office": "192.168.10.0/24", "iot": "192.168.20.0/24", "service": "192.168.30.0/24"}
ADDRESSES = {"office": "192.168.10.100", "iot": "192.168.20.100", "service": "192.168.30.10"}
GATEWAYS = {"office": "192.168.10.1", "iot": "192.168.20.1", "service": "192.168.30.1"}
SERVICE_IP = ADDRESSES["service"]
CLOUD_IP = "10.89.0.1"
ROUTER_VPN_IP = "10.89.0.2"
ROUTER_WAN_IP = "192.168.200.50"

DASHBOARD_PORT = 8080
SERVICES = {DASHBOARD_PORT: "看板", 1883: "MQTT", 22: "SSH"}
ALLOWED = {"office": (DASHBOARD_PORT,), "iot": (1883,), "vpn": (DASHBOARD_PORT, 22), "wan": ()}
POLICY = {role: {port: port in allowed for port in sorted(SERVICES)} for role, allowed in ALLOWED.items()}

# Each source selects its own OpenWrt interface. WAN/VPN are VMware-specific.
SOURCES = {
    "office": ("办公区", SUBNETS["office"], GATEWAYS["office"],
               f"办公终端 {ADDRESSES['office']} 只读看板，与 IoT 终端相互隔离。"),
    "iot": ("IoT 采集区", SUBNETS["iot"], GATEWAYS["iot"],
            f"采集器 {ADDRESSES['iot']} 向 MQTT 发布数据，账号权限限定到设备主题。"),
    "vpn": ("远程运维", CLOUD_IP + "/32", ROUTER_VPN_IP,
            "指定运维端经 WireGuard 访问看板和 SSH，登录仍需授权密钥。"),
    "wan": ("WAN 直连", "192.168.200.0/24", ROUTER_WAN_IP,
            "VMnet8 宿主从 OpenWrt 的 WAN 侧直连服务主机时，三个端口都应拒绝。"),
}


def warehouse_plan():
    return {
        "scope": "vmware_baseline",
        "observed": False,
        "router": "OpenWrt",
        "destination": {"address": SERVICE_IP, "segment": SUBNETS["service"], "gateway": GATEWAYS["service"]},
        "services": [{"label": label, "port": port, "protocol": "tcp"} for port, label in SERVICES.items()],
        "sources": [{"id": role, "label": name, "segment": segment, "router_address": address,
                     "description": description, "allowed_ports": list(ALLOWED[role])}
                    for role, (name, segment, address, description) in SOURCES.items()],
    }
