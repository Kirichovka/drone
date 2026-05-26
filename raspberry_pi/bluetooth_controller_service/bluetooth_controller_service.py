from __future__ import annotations

import json
import queue
import re
import signal
import subprocess
import time
from pathlib import Path
from threading import Event, Thread
from typing import Any

from common.mqtt_helpers import decode_json, make_client, publish_json, reason_ok, topic, utc_now
from common.settings import SETTINGS


stop_event = Event()
commands: queue.Queue[dict[str, Any]] = queue.Queue()
MEMORY_FILE = Path(__file__).with_name("controller_memory.json")
ADDRESS_RE = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")


def log(message: str) -> None:
    print(f"[bluetooth-controller] {message}", flush=True)


def normalize_address(value: str) -> str:
    value = value.strip().replace("-", ":").upper()
    if len(value) == 12 and ":" not in value:
        value = ":".join(value[index : index + 2] for index in range(0, 12, 2))
    if not ADDRESS_RE.match(value):
        raise ValueError(f"Invalid Bluetooth address: {value}")
    return value


def run_bluetoothctl(*args: str, timeout: int = 20) -> tuple[int, str]:
    completed = subprocess.run(
        ["bluetoothctl", *args],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
        check=False,
    )
    output = completed.stdout.strip()
    if output:
        log(f"bluetoothctl {' '.join(args)} -> {output}")
    return completed.returncode, output


def run_bluetoothctl_scan(timeout: int = 8) -> str:
    completed = subprocess.run(
        ["bluetoothctl", "--timeout", str(timeout), "scan", "on"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout + 5,
        check=False,
    )
    output = completed.stdout.strip()
    if output:
        log(f"bluetoothctl scan -> {output}")
    return output


def load_memory() -> dict[str, Any]:
    if not MEMORY_FILE.exists():
        return {}
    try:
        return json.loads(MEMORY_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_memory(data: dict[str, Any]) -> None:
    MEMORY_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


class BluetoothController:
    def __init__(self) -> None:
        self.address = ""
        self.name = SETTINGS.bluetooth_controller_name
        self.connected = False
        self.reader_thread: Thread | None = None
        self.last_payload: dict[str, Any] | None = None

        memory = load_memory()
        configured = SETTINGS.bluetooth_controller_address or memory.get("address", "")
        if configured:
            self.address = normalize_address(configured)
        if memory.get("name"):
            self.name = memory["name"]

    def remember(self, address: str, name: str | None = None) -> None:
        self.address = normalize_address(address)
        if name:
            self.name = name
        save_memory({"address": self.address, "name": self.name, "remembered_at": utc_now()})
        log(f"remembered {self.name} {self.address}")

    def bluetooth_status(self) -> dict[str, Any]:
        output = ""
        if self.address:
            _, output = run_bluetoothctl("info", self.address, timeout=10)
        self.connected = "Connected: yes" in output
        return self.status("connected" if self.connected else "known")

    def connect(self, address: str | None = None, name: str | None = None, pair: bool = False) -> dict[str, Any]:
        if address:
            self.remember(address, name)
        if not self.address:
            raise ValueError("No Bluetooth controller address is configured")

        run_bluetoothctl("power", "on", timeout=10)
        _, info_before = run_bluetoothctl("info", self.address, timeout=10)
        if "not available" in info_before.lower():
            run_bluetoothctl_scan(timeout=8)
        run_bluetoothctl("agent", "NoInputNoOutput", timeout=10)
        run_bluetoothctl("default-agent", timeout=10)
        run_bluetoothctl("trust", self.address, timeout=10)
        if pair:
            subprocess.run(
                ["bluetoothctl", "--agent", "NoInputNoOutput", "--timeout", "45", "pair", self.address],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=50,
                check=False,
            )
        rc, output = run_bluetoothctl("connect", self.address, timeout=35)
        self.connected = rc == 0 and ("Connection successful" in output or "Connected: yes" in output)
        if not self.connected:
            _, info = run_bluetoothctl("info", self.address, timeout=10)
            self.connected = "Connected: yes" in info

        if self.connected:
            self.start_reader()
            return self.status("connected")
        return self.status("connect_failed", error=output or "bluetoothctl connect failed")

    def disconnect(self) -> dict[str, Any]:
        if self.address:
            run_bluetoothctl("disconnect", self.address, timeout=10)
        self.connected = False
        return self.status("disconnected")

    def start_reader(self) -> None:
        if self.reader_thread and self.reader_thread.is_alive():
            return
        self.reader_thread = Thread(target=self.read_input_loop, daemon=True)
        self.reader_thread.start()

    def read_input_loop(self) -> None:
        try:
            from evdev import AbsInfo, InputDevice, categorize, ecodes, list_devices
        except Exception as exc:
            log(f"evdev unavailable: {exc}")
            return

        device = None
        while not stop_event.is_set() and device is None:
            for path in list_devices():
                candidate = InputDevice(path)
                name_ok = self.name.lower() in candidate.name.lower() or "wireless controller" in candidate.name.lower()
                if name_ok:
                    device = candidate
                    break
            if device is None:
                time.sleep(1)

        if device is None:
            return

        log(f"reading input from {device.path} {device.name}")
        axis_values = {"x": 0.0, "y": 0.0}
        buttons: dict[str, bool] = {}
        last_publish = 0.0

        def axis(event_code: int, value: int) -> tuple[str, float] | None:
            if event_code == ecodes.ABS_X:
                name = "x"
                invert = False
            elif event_code == ecodes.ABS_Y:
                name = "y"
                invert = True
            else:
                return None

            info: AbsInfo = device.absinfo(event_code)
            center = (info.max + info.min) / 2
            span = max(1, (info.max - info.min) / 2)
            normalized = (float(value) - center) / span
            if invert:
                normalized = -normalized
            if abs(normalized) < 0.08:
                normalized = 0.0
            return name, max(-1.0, min(1.0, normalized))

        try:
            for event in device.read_loop():
                if stop_event.is_set():
                    break

                if event.type == ecodes.EV_ABS:
                    mapped = axis(event.code, event.value)
                    if mapped:
                        axis_values[mapped[0]] = mapped[1]
                elif event.type == ecodes.EV_KEY:
                    key = categorize(event)
                    key_name = key.keycode if isinstance(key.keycode, str) else key.keycode[0]
                    buttons[key_name] = bool(key.keystate)

                now = time.monotonic()
                if now - last_publish < 0.05:
                    continue
                last_publish = now

                stop_button = buttons.get("BTN_SOUTH", False) or buttons.get("BTN_MODE", False)
                self.last_payload = {
                    "device_id": SETTINGS.device_id,
                    "service": "controller",
                    "event": "input",
                    "timestamp": utc_now(),
                    "address": self.address,
                    "name": self.name,
                    "x": round(axis_values["x"], 3),
                    "y": round(axis_values["y"], 3),
                    "button": bool(stop_button),
                    "buttons": buttons,
                }
                if mqtt_client:
                    publish_json(mqtt_client, topic("status", "controller"), self.last_payload, retain=False)
        except OSError as exc:
            log(f"input reader stopped: {exc}")

    def status(self, event: str, request_id: str | None = None, error: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "device_id": SETTINGS.device_id,
            "service": "controller",
            "event": event,
            "timestamp": utc_now(),
            "address": self.address,
            "name": self.name,
            "connected": self.connected,
        }
        if request_id:
            payload["request_id"] = request_id
        if error:
            payload["error"] = error
        return payload


controller: BluetoothController | None = None
mqtt_client: Any = None


def handle_stop(signum: int, frame: Any) -> None:
    stop_event.set()


def on_connect(client, userdata, flags, reason_code, properties=None) -> None:
    if not reason_ok(reason_code):
        return

    client.subscribe(topic("commands", "bluetooth"))
    publish_json(client, topic("events"), {"service": "controller", "event": "connected", "timestamp": utc_now()})
    if controller:
        publish_json(client, topic("status", "controller"), controller.bluetooth_status(), retain=True)


def on_message(client, userdata, message) -> None:
    try:
        commands.put(decode_json(message.payload))
    except Exception as exc:
        publish_json(
            client,
            topic("status", "controller"),
            {
                "device_id": SETTINGS.device_id,
                "service": "controller",
                "event": "error",
                "timestamp": utc_now(),
                "error": str(exc),
            },
            retain=True,
        )


def run_command(client, command: dict[str, Any]) -> None:
    if controller is None:
        return

    request_id = command.get("request_id")
    try:
        action = command.get("action", "connect")
        if action in {"remember", "remember_and_connect"}:
            controller.remember(str(command["address"]), command.get("name"))
            status = controller.status("remembered", request_id=request_id)
            publish_json(client, topic("status", "controller"), status, retain=True)
            if action == "remember":
                return
            action = "connect"

        if action == "connect":
            delay_ms = int(command.get("connect_delay_ms", 0))
            if delay_ms > 0:
                time.sleep(min(delay_ms, 30000) / 1000)
            status = controller.connect(
                address=command.get("address"),
                name=command.get("name"),
                pair=bool(command.get("pair", False)),
            )
        elif action == "disconnect":
            status = controller.disconnect()
        elif action == "status":
            status = controller.bluetooth_status()
        else:
            raise ValueError(f"Unknown action: {action}")

        status["request_id"] = request_id
        publish_json(client, topic("status", "controller"), status, retain=True)
    except Exception as exc:
        publish_json(
            client,
            topic("status", "controller"),
            controller.status("error", request_id=request_id, error=str(exc)),
            retain=True,
        )


def main() -> None:
    global controller, mqtt_client

    signal.signal(signal.SIGINT, handle_stop)
    signal.signal(signal.SIGTERM, handle_stop)

    controller = BluetoothController()
    mqtt_client = make_client("controller", on_connect=on_connect, on_message=on_message)
    mqtt_client.connect(SETTINGS.mqtt_host, SETTINGS.mqtt_port, keepalive=60)
    mqtt_client.loop_start()

    last_auto_connect = 0.0
    try:
        while not stop_event.is_set():
            try:
                command = commands.get(timeout=0.25)
            except queue.Empty:
                if (
                    SETTINGS.bluetooth_controller_auto_connect
                    and controller.address
                    and time.monotonic() - last_auto_connect >= SETTINGS.bluetooth_controller_retry_seconds
                ):
                    last_auto_connect = time.monotonic()
                    if not controller.bluetooth_status()["connected"]:
                        status = controller.connect()
                        publish_json(mqtt_client, topic("status", "controller"), status, retain=True)
                continue
            run_command(mqtt_client, command)
    finally:
        publish_json(mqtt_client, topic("events"), {"service": "controller", "event": "stopped", "timestamp": utc_now()})
        time.sleep(0.1)
        mqtt_client.loop_stop()
        mqtt_client.disconnect()


if __name__ == "__main__":
    main()
