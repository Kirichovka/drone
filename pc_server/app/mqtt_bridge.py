from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import paho.mqtt.client as mqtt

from .config import Settings


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _make_client(client_id: str) -> mqtt.Client:
    try:
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    except (AttributeError, TypeError):
        return mqtt.Client(client_id=client_id)


def _reason_ok(reason_code: Any) -> bool:
    if hasattr(reason_code, "is_failure"):
        return not reason_code.is_failure
    try:
        return int(reason_code) == 0
    except (TypeError, ValueError):
        return str(reason_code).lower() in {"0", "success"}


class MqttBridge:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.client = _make_client(f"pc-server-{uuid4().hex[:8]}")
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.connected = False
        self._lock = threading.RLock()
        self._devices: dict[str, dict[str, Any]] = {}
        self._last_joystick_command_at = 0.0

        if settings.mqtt_username:
            self.client.username_pw_set(settings.mqtt_username, settings.mqtt_password)

    def start(self) -> None:
        self.client.connect(self.settings.mqtt_host, self.settings.mqtt_port, keepalive=60)
        self.client.loop_start()

    def stop(self) -> None:
        self.client.loop_stop()
        self.client.disconnect()

    def publish_command(self, device_id: str, target: str, payload: dict[str, Any]) -> dict[str, Any]:
        request_id = payload.get("request_id") or uuid4().hex
        command = {
            **payload,
            "request_id": request_id,
            "sent_at": _utc_now(),
            "source": "pc_server",
        }
        topic = f"{self.settings.mqtt_topic_prefix}/{device_id}/commands/{target}"
        message = json.dumps(command, separators=(",", ":"))
        result = self.client.publish(topic, message, qos=0, retain=False)
        return {"topic": topic, "request_id": request_id, "mqtt_result": result.rc}

    def _publish_routed_command(self, device_id: str, target: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.publish_command(device_id, target, {**payload, "routed": True})

    def devices(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            devices = json.loads(json.dumps(self._devices))
            for device in devices.values():
                device["known"] = True
            return devices

    def device(self, device_id: str) -> dict[str, Any] | None:
        with self._lock:
            device = self._devices.get(device_id)
            if not device:
                return None
            result = json.loads(json.dumps(device))
            result["known"] = True
            return result

    def _on_connect(self, client: mqtt.Client, userdata: Any, flags: Any, reason_code: Any, properties: Any = None) -> None:
        self.connected = _reason_ok(reason_code)
        if not self.connected:
            return

        prefix = self.settings.mqtt_topic_prefix
        client.subscribe(f"{prefix}/+/telemetry")
        client.subscribe(f"{prefix}/+/events")
        client.subscribe(f"{prefix}/+/status/#")

    def _on_message(self, client: mqtt.Client, userdata: Any, message: mqtt.MQTTMessage) -> None:
        parts = message.topic.split("/")
        prefix = self.settings.mqtt_topic_prefix

        if len(parts) < 3 or parts[0] != prefix:
            return

        device_id = parts[1]
        group = parts[2]
        subtopic = "/".join(parts[3:])

        try:
            payload = json.loads(message.payload.decode("utf-8"))
        except json.JSONDecodeError:
            payload = {"raw": message.payload.decode("utf-8", errors="replace")}

        with self._lock:
            device = self._devices.setdefault(
                device_id,
                {
                    "device_id": device_id,
                    "last_seen": None,
                    "telemetry": {},
                    "status": {},
                    "events": [],
                },
            )
            device["last_seen"] = _utc_now()

            if group == "telemetry":
                device["telemetry"] = payload
            elif group == "status":
                key = subtopic or "default"
                device["status"][key] = payload
            elif group == "events":
                device["events"].append(payload)
                device["events"] = device["events"][-50:]

        self._route_joystick_to_motors(device_id, group, subtopic, payload, retained=bool(message.retain))

    def _axis(self, payload: dict[str, Any], name: str) -> float | None:
        value = payload.get(name)
        if value is None:
            value = payload.get("axes", {}).get(name)
        if value is None:
            return None
        try:
            return max(-1.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return None

    def _with_deadzone(self, value: float) -> float:
        deadzone = max(0.0, min(0.9, self.settings.joystick_deadzone))
        if abs(value) <= deadzone:
            return 0.0
        scaled = (abs(value) - deadzone) / (1.0 - deadzone)
        return scaled if value > 0 else -scaled

    def _set_router_status(self, status: dict[str, Any]) -> None:
        with self._lock:
            device = self._devices.setdefault(
                self.settings.joystick_target_device,
                {
                    "device_id": self.settings.joystick_target_device,
                    "last_seen": _utc_now(),
                    "telemetry": {},
                    "status": {},
                    "events": [],
                },
            )
            device["status"]["joystick_router"] = status

    def _route_joystick_to_motors(
        self,
        device_id: str,
        group: str,
        subtopic: str,
        payload: dict[str, Any],
        retained: bool = False,
    ) -> None:
        if retained:
            return
        if not self.settings.joystick_to_motors_enabled:
            return
        is_pico_joystick = device_id == self.settings.joystick_source_device and group == "telemetry"
        is_bluetooth_controller = (
            device_id == self.settings.bluetooth_controller_source_device
            and group == "status"
            and subtopic == self.settings.bluetooth_controller_status_key
        )
        if not is_pico_joystick and not is_bluetooth_controller:
            return

        x = self._axis(payload, "x")
        y = self._axis(payload, "y")
        if x is None or y is None:
            return

        now = time.monotonic()
        interval = max(40, self.settings.joystick_command_interval_ms) / 1000.0
        if now - self._last_joystick_command_at < interval:
            return
        self._last_joystick_command_at = now

        button_pressed = bool(payload.get("button") or payload.get("button_pressed"))
        if button_pressed and self.settings.joystick_button_stops:
            left_speed = 0.0
            right_speed = 0.0
        else:
            steering = self._with_deadzone(x)
            throttle = self._with_deadzone(y)
            left_speed = max(-1.0, min(1.0, throttle + steering))
            right_speed = max(-1.0, min(1.0, throttle - steering))

        command = {
            "left_speed": round(left_speed, 3),
            "right_speed": round(right_speed, 3),
            "hold_ms": max(100, self.settings.joystick_hold_ms),
            "source_device": device_id,
            "source_service": "joystick",
        }
        result = self._publish_routed_command(self.settings.joystick_target_device, "motors", command)
        self._set_router_status(
            {
                "service": "joystick_router",
                "event": "routed",
                "timestamp": _utc_now(),
                "source_device": device_id,
                "target_device": self.settings.joystick_target_device,
                "x": x,
                "y": y,
                "button": button_pressed,
                "left_speed": command["left_speed"],
                "right_speed": command["right_speed"],
                "request_id": result["request_id"],
            }
        )
