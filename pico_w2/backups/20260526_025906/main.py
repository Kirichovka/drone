import gc
import network
import socket
import time
from machine import ADC, Pin, freq, unique_id
import binascii
import _thread
import pico_crsf_transmitter


try:
    import wifi_config
except Exception:
    wifi_config = None


led = Pin("LED", Pin.OUT)
led_state = True
led.on()
temp_adc = ADC(4)
vsys_adc = ADC(29)
request_count = 0
latest_controller = {
    "connected": False,
    "source": "",
    "packet": 0,
    "buttons": 0,
    "lt": 0,
    "rt": 0,
    "lx": 0,
    "ly": 0,
    "rx": 0,
    "ry": 0,
    "updated_ms": 0,
}


# Initialize CRSF Transmitter on Core 1
tx = pico_crsf_transmitter.CRSFTransmitter(pin_tx=2, baud=420000, rate_hz=150, send_heartbeat=True)

def crsf_thread():
    while True:
        try:
            # Watchdog: if no update from gamepad for > 500ms, force failsafe (throttle zero, others center)
            now = time.ticks_ms()
            age = time.ticks_diff(now, latest_controller["updated_ms"]) if latest_controller["updated_ms"] else 999999
            if age > 500:
                tx.set_primary_controls(1000, 1500, 1500, 1500)
            tx.send_frame()
            tx.maybe_send_heartbeat()
            time.sleep_ms(tx.frame_interval_ms)
        except Exception:
            time.sleep_ms(50)

_thread.start_new_thread(crsf_thread, ())



def config_value(name, default=None):
    return getattr(wifi_config, name, default) if wifi_config else default


def read_vsys_voltage(samples=30):
    values = []
    for _ in range(samples):
        raw = vsys_adc.read_u16()
        if raw:
            values.append(raw)
        time.sleep_ms(10)
    if not values:
        return None
    values.sort()
    return values[len(values) // 2] * 3.3 / 65535 * 3


def connect_station(ssid, password):
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    if not wlan.isconnected():
        wlan.connect(ssid, password)
        timeout_s = int(config_value("CONNECT_TIMEOUT_S", 25))
        for _ in range(timeout_s):
            if wlan.isconnected():
                break
            time.sleep(1)
    return wlan


def start_access_point():
    ap = network.WLAN(network.AP_IF)
    ap.active(True)
    suffix = binascii.hexlify(unique_id()).decode()[-4:].upper()
    ssid = config_value("AP_SSID", "Pico2W-" + suffix)
    password = config_value("AP_PASSWORD", "pico2w123")
    ap.config(essid=ssid, password=password)
    for _ in range(20):
        if ap.active():
            break
        time.sleep_ms(250)
    return ap


def has_internet():
    try:
        addr = socket.getaddrinfo("1.1.1.1", 53)[0][-1]
        probe = socket.socket()
        probe.settimeout(3)
        probe.connect(addr)
        probe.close()
        return True
    except Exception:
        return False


boot_vsys_voltage = read_vsys_voltage()
mode = config_value("MODE", "sta")
ssid = config_value("SSID", "")
password = config_value("PASSWORD", "")

if mode == "ap" or not ssid:
    net = start_access_point()
    net_mode = "ap"
else:
    net = connect_station(ssid, password)
    net_mode = "sta"
    if not net.isconnected() and config_value("FALLBACK_AP", True):
        network.WLAN(network.STA_IF).active(False)
        net = start_access_point()
        net_mode = "ap"

ip = net.ifconfig()[0]
print("Network mode:", net_mode)
print("IP:", ip)

addr = socket.getaddrinfo("0.0.0.0", 80)[0][-1]
server = socket.socket()
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(addr)
server.listen(1)
print("Web server listening on http://%s/" % ip)


def read_average(adc, samples=8):
    total = 0
    for _ in range(samples):
        total += adc.read_u16()
        time.sleep_ms(2)
    return total / samples


def telemetry():
    temp_raw = read_average(temp_adc)
    temp_voltage = temp_raw * 3.3 / 65535
    temperature_c = 27 - ((temp_voltage - 0.706) / 0.001721)
    live_vsys_voltage = read_vsys_voltage(8)
    rssi = None
    if net_mode == "sta" and net.isconnected():
        try:
            rssi = net.status("rssi")
        except Exception:
            rssi = None
    return {
        "mode": net_mode,
        "ip": net.ifconfig()[0],
        "connected": net.isconnected() if net_mode == "sta" else net.active(),
        "internet": has_internet() if net_mode == "sta" and net.isconnected() else False,
        "wifi_status": net.status(),
        "rssi": rssi,
        "temperature_c": temperature_c,
        "vsys_voltage": live_vsys_voltage if live_vsys_voltage is not None else boot_vsys_voltage,
        "vsys_live": live_vsys_voltage is not None,
        "cpu_hz": freq(),
        "free_memory": gc.mem_free(),
        "uptime_s": time.ticks_ms() // 1000,
        "requests": request_count,
        "led": led_state,
        "controller_connected": latest_controller["connected"],
        "controller_packet": latest_controller["packet"],
        "controller_age_ms": time.ticks_diff(time.ticks_ms(), latest_controller["updated_ms"]) if latest_controller["updated_ms"] else None,
    }


def json_response(data):
    items = []
    for key, value in data.items():
        if value is None:
            encoded = "null"
        elif isinstance(value, bool):
            encoded = "true" if value else "false"
        elif isinstance(value, (int, float)):
            encoded = str(value)
        else:
            encoded = '"%s"' % str(value).replace("\\", "\\\\").replace('"', '\\"')
        items.append('"%s":%s' % (key, encoded))
    return "{" + ",".join(items) + "}"


def parse_query(path):
    if b"?" not in path:
        return path, {}
    route, query = path.split(b"?", 1)
    params = {}
    for part in query.split(b"&"):
        if b"=" in part:
            key, value = part.split(b"=", 1)
            params[key.decode()] = value.decode().replace("+", " ")
    return route, params


def parse_int(params, key, default=0):
    try:
        return int(params.get(key, default))
    except Exception:
        return default


while True:
    client, remote = server.accept()
    request = client.recv(1024)
    request_count += 1
    first_line = request.split(b"\r\n", 1)[0]
    path = b"/"
    parts = first_line.split()
    if len(parts) >= 2:
        path = parts[1]
    path, params = parse_query(path)

    if path == b"/api/led":
        led_state = params.get("state", "on") != "off"
        if led_state:
            led.on()
            state = "on"
        else:
            led.off()
            state = "off"
        body = json_response({"ok": True, "led": state})
        content_type = "application/json; charset=utf-8"
    elif path == b"/api/controller":
        latest_controller["connected"] = params.get("connected", "1") not in ("0", "false", "False")
        latest_controller["source"] = params.get("source", "pc")
        latest_controller["packet"] = parse_int(params, "packet")
        latest_controller["buttons"] = parse_int(params, "buttons")
        latest_controller["lt"] = parse_int(params, "lt")
        latest_controller["rt"] = parse_int(params, "rt")
        latest_controller["lx"] = parse_int(params, "lx")
        latest_controller["ly"] = parse_int(params, "ly")
        latest_controller["rx"] = parse_int(params, "rx")
        latest_controller["ry"] = parse_int(params, "ry")
        latest_controller["updated_ms"] = time.ticks_ms()
        
        # Real-time mapping from Gamepad to CRSF channels (1000 to 2000 us)
        if latest_controller["connected"]:
            # Throttle: Stick Up is 32767 -> 2000us, Stick Down is -32768 -> 1000us
            ly_val = latest_controller["ly"]
            throttle_us = 1000 + int((ly_val + 32768) * 1000 / 65535)
            
            # Roll: Stick Right is 32767 -> 2000us, Left is -32768 -> 1000us
            rx_val = latest_controller["rx"]
            roll_us = 1500 + int(rx_val * 500 / 32768)
            
            # Pitch: Stick Up is 32767 -> 2000us, Down is -32768 -> 1000us
            ry_val = latest_controller["ry"]
            pitch_us = 1500 + int(ry_val * 500 / 32768)
            
            # Yaw: Stick Right is 32767 -> 2000us, Left is -32768 -> 1000us
            lx_val = latest_controller["lx"]
            yaw_us = 1500 + int(lx_val * 500 / 32768)
            
            tx.set_primary_controls(
                throttle_us=throttle_us,
                roll_us=roll_us,
                pitch_us=pitch_us,
                yaw_us=yaw_us
            )
        else:
            tx.set_primary_controls(1000, 1500, 1500, 1500)

        body = json_response({"ok": True, "controller": latest_controller["connected"], "packet": latest_controller["packet"]})
        content_type = "application/json; charset=utf-8"
    elif path == b"/api/controller/status":
        data = {}
        for key, value in latest_controller.items():
            data[key] = value
        data["age_ms"] = time.ticks_diff(time.ticks_ms(), latest_controller["updated_ms"]) if latest_controller["updated_ms"] else None
        body = json_response(data)
        content_type = "application/json; charset=utf-8"
    elif path == b"/api/status":
        body = json_response(telemetry())
        content_type = "application/json; charset=utf-8"
    else:
        data = telemetry()
        body = """<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Pico 2 W</title>
  <style>
    body { font-family: system-ui, sans-serif; margin: 28px; line-height: 1.4; background: #f6f7f9; color: #111827; }
    h1 { margin-top: 0; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 10px; }
    .box { background: white; border: 1px solid #d8dde5; border-radius: 8px; padding: 12px; }
    .label { color: #5b6472; font-size: 13px; }
    .value { font-size: 20px; font-weight: 700; margin-top: 6px; }
  </style>
</head>
<body>
  <h1>Pico 2 W</h1>
  <div class="grid">
    <div class="box"><div class="label">Mode</div><div class="value">%s</div></div>
    <div class="box"><div class="label">IP</div><div class="value">%s</div></div>
    <div class="box"><div class="label">Internet</div><div class="value">%s</div></div>
    <div class="box"><div class="label">Chip temp</div><div class="value">%.1f C</div></div>
    <div class="box"><div class="label">CPU</div><div class="value">%.0f MHz</div></div>
    <div class="box"><div class="label">Free memory</div><div class="value">%d B</div></div>
    <div class="box"><div class="label">Uptime</div><div class="value">%d s</div></div>
  </div>
</body>
</html>
""" % (
            data["mode"],
            data["ip"],
            "yes" if data["internet"] else "no",
            data["temperature_c"],
            data["cpu_hz"] / 1000000,
            data["free_memory"],
            data["uptime_s"],
        )
        content_type = "text/html; charset=utf-8"

    response = (
        "HTTP/1.1 200 OK\r\n"
        "Content-Type: %s\r\n"
        "Connection: close\r\n"
        "Content-Length: %d\r\n"
        "\r\n"
        "%s"
    ) % (content_type, len(body.encode("utf-8")), body)
    client.send(response.encode("utf-8"))
    client.close()
