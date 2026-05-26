from __future__ import annotations

import signal
import time
from threading import Event
from typing import Any

from common.mqtt_helpers import decode_json, make_client, publish_json, reason_ok, topic, utc_now
from common.settings import SETTINGS


stop_event = Event()


def log(message: str) -> None:
    print(f"[servo] {message}", flush=True)


class ServoController:
    def __init__(self) -> None:
        from adafruit_servokit import ServoKit

        self.channels = SETTINGS.servo_channels
        self.kit = ServoKit(channels=16, address=SETTINGS.pca9685_address)
        self.angles: dict[int, float | None] = {channel: None for channel in self.channels}

        for channel in self.channels:
            servo = self.kit.servo[channel]
            servo.set_pulse_width_range(SETTINGS.servo_min_pulse, SETTINGS.servo_max_pulse)
            servo.actuation_range = SETTINGS.servo_actuation_range
        log(
            "ready "
            f"address=0x{SETTINGS.pca9685_address:02x} "
            f"channels={self.channels} "
            f"pulse={SETTINGS.servo_min_pulse}-{SETTINGS.servo_max_pulse}"
        )

    def set_angle(self, channel: int, angle: float) -> None:
        if channel not in self.channels:
            raise ValueError(f"Channel {channel} is not enabled")
        if angle < 0 or angle > SETTINGS.servo_actuation_range:
            raise ValueError(f"Angle must be between 0 and {SETTINGS.servo_actuation_range}")

        self.kit.servo[channel].angle = angle
        self.angles[channel] = angle
        log(f"channel={channel} angle={angle}")

    def apply(self, command: dict[str, Any]) -> dict[str, Any]:
        action = command.get("action")
        log(f"command={command}")

        if action == "sweep":
            return self.sweep(command)

        if "angles" in command:
            for raw_channel, raw_angle in command["angles"].items():
                self.set_angle(int(raw_channel), float(raw_angle))
        elif command.get("channel") == "all":
            angle = float(command["angle"])
            for channel in self.channels:
                self.set_angle(channel, angle)
        else:
            self.set_angle(int(command["channel"]), float(command["angle"]))

        return self.status("applied", request_id=command.get("request_id"))

    def sweep(self, command: dict[str, Any]) -> dict[str, Any]:
        channels = [int(channel) for channel in command.get("channels", self.channels)]
        angles = [float(angle) for angle in command.get("angles", [0, 90, 180, SETTINGS.servo_home_angle])]
        delay_ms = max(50, min(int(command.get("delay_ms", 650)), 5000))
        repeat = max(1, min(int(command.get("repeat", 1)), 5))

        for channel in channels:
            if channel not in self.channels:
                raise ValueError(f"Channel {channel} is not enabled")
        for angle in angles:
            if angle < 0 or angle > SETTINGS.servo_actuation_range:
                raise ValueError(f"Angle must be between 0 and {SETTINGS.servo_actuation_range}")

        log(f"sweep channels={channels} angles={angles} delay_ms={delay_ms} repeat={repeat}")
        for _ in range(repeat):
            for angle in angles:
                if stop_event.is_set():
                    break
                for channel in channels:
                    self.set_angle(channel, angle)
                time.sleep(delay_ms / 1000)

        return self.status("sweep_done", request_id=command.get("request_id"))

    def center(self) -> None:
        for channel in self.channels:
            self.set_angle(channel, SETTINGS.servo_home_angle)

    def status(self, event: str, request_id: str | None = None, error: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "device_id": SETTINGS.device_id,
            "service": "servo",
            "event": event,
            "timestamp": utc_now(),
            "angles": {str(channel): angle for channel, angle in self.angles.items()},
        }
        if request_id:
            payload["request_id"] = request_id
        if error:
            payload["error"] = error
        return payload


controller: ServoController | None = None


def handle_stop(signum: int, frame: Any) -> None:
    stop_event.set()


def on_connect(client, userdata, flags, reason_code, properties=None) -> None:
    if not reason_ok(reason_code):
        return

    client.subscribe(topic("commands", "servo"))
    publish_json(client, topic("events"), {"service": "servo", "event": "connected", "timestamp": utc_now()})
    if controller:
        publish_json(client, topic("status", "servo"), controller.status("ready"), retain=True)


def on_message(client, userdata, message) -> None:
    if controller is None:
        return

    try:
        command = decode_json(message.payload)
        status = controller.apply(command)
    except Exception as exc:
        log(f"error={exc}")
        request_id = None
        try:
            request_id = decode_json(message.payload).get("request_id")
        except Exception:
            pass
        status = controller.status("error", request_id=request_id, error=str(exc))

    publish_json(client, topic("status", "servo"), status, retain=True)


def main() -> None:
    global controller

    signal.signal(signal.SIGINT, handle_stop)
    signal.signal(signal.SIGTERM, handle_stop)

    controller = ServoController()
    client = make_client("servo", on_connect=on_connect, on_message=on_message)
    client.connect(SETTINGS.mqtt_host, SETTINGS.mqtt_port, keepalive=60)
    client.loop_start()

    try:
        while not stop_event.is_set():
            stop_event.wait(0.5)
    finally:
        if SETTINGS.servo_center_on_exit:
            controller.center()
            publish_json(client, topic("status", "servo"), controller.status("centered"), retain=True)
        publish_json(client, topic("events"), {"service": "servo", "event": "stopped", "timestamp": utc_now()})
        time.sleep(0.1)
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()
