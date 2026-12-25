"""Sent over stdin to the disposable Compose publisher by check_integration.py."""
import errno
import json
from pathlib import Path
import socket
import sys
import threading

if __name__ == "__main__":
    sys.path.insert(0, "/sim")
from publish_sensor import TOPIC, make_payload, read_credentials

READ_WINDOW_SECONDS = 3


def viewer_access(ip):
    # Direct IP avoids mistaking network-scoped DNS for transport isolation.
    try:
        with socket.create_connection((ip, 8080), timeout=3):
            return "connected"
    except TimeoutError:
        return "timeout"
    except OSError as error:
        return "no_route" if error.errno == errno.ENETUNREACH else "inconclusive"


def check(ip, seq, mqtt=None):
    if mqtt is None:
        import paho.mqtt.client as mqtt

    username, password = read_credentials(Path("/sim/device.env"), require_demo=True)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5, reconnect_on_failure=False)
    client.username_pw_set(username, password)
    subscribed, published, received = threading.Event(), threading.Event(), threading.Event()
    disconnected = threading.Event()
    result = {}
    subscription_mid = None
    published_mid = None

    def connected(client, userdata, flags, reason, properties):
        nonlocal subscription_mid
        if not reason.is_failure:
            rc, mid = client.subscribe(TOPIC, qos=1)
            if rc == mqtt.MQTT_ERR_SUCCESS:
                subscription_mid = mid

    def suback(client, userdata, mid, reasons, properties):
        if mid == subscription_mid and len(reasons) == 1:
            result["suback"] = reasons[0].value
        subscribed.set()

    def puback(client, userdata, mid, reason, properties):
        nonlocal published_mid
        published_mid = mid
        result["puback"] = reason.value
        published.set()

    client.on_connect = connected
    client.on_disconnect = lambda *_: disconnected.set()
    client.on_subscribe = suback
    client.on_publish = puback
    client.on_message = lambda *_: received.set()
    client.connect_timeout = 5
    if client.connect("broker", 1883, 15) != mqtt.MQTT_ERR_SUCCESS:
        raise RuntimeError("MQTT connection failed")
    try:
        if client.loop_start() != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError("MQTT loop failed")
        # A single QoS 1 filter can receive QoS 0/1 or explicit MQTT 5 Not authorized.
        if not subscribed.wait(5) or result.get("suback") not in (0, 1, 0x87):
            raise RuntimeError("Missing or inconclusive SUBACK")
        info = client.publish(TOPIC, make_payload(seq), qos=1)
        if info.rc != mqtt.MQTT_ERR_SUCCESS or not published.wait(5) or published_mid != info.mid:
            raise RuntimeError("Missing or mismatched PUBACK")
        # Some brokers grant the filter but enforce the read ACL at delivery time.
        if disconnected.wait(READ_WINDOW_SECONDS) or not client.is_connected():
            raise RuntimeError("MQTT disconnected during observation")
        result["read_window_seconds"] = READ_WINDOW_SECONDS
        result["dashboard_tcp"] = viewer_access(ip)
        if disconnected.is_set() or not client.is_connected():
            raise RuntimeError("MQTT disconnected during probe")
        result["read_delivery"] = received.is_set()
        return result
    finally:
        client.disconnect()
        client.loop_stop()


if __name__ == "__main__":
    print(json.dumps(check(sys.argv[1], int(sys.argv[2]))))
