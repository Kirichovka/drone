from __future__ import annotations

import queue
import signal
import time
from threading import Event
from typing import Any

from common.mqtt_helpers import decode_json, make_client, publish_json, reason_ok, topic, utc_now
from common.settings import SETTINGS


stop_event = Event()
commands: queue.Queue[dict[str, Any]] = queue.Queue()


class MotorController:
    def __init__(self) -> None:
        from gpiozero import Motor

        self.left = Motor(
            forward=SETTINGS.left_forward_pin,
            backward=SETTINGS.left_backward_pin,
            enable=SETTINGS.left_enable_pin,
            pwm=True,
        )
        self.right = Motor(
            forward=SETTINGS.right_forward_pin,
            backward=SETTINGS.right_backward_pin,
            enable=SETTINGS.right_enable_pin,
            pwm=True,
        )
        self.left_speed = 0.0
        self.right_speed = 0.0

    def _set_one(self, motor, speed: float) -> None:
        speed = max(-1.0, min(1.0, speed))
        if speed > 0:
            motor.forward(speed)
        elif speed < 0:
            motor.backward(abs(speed))
        else:
            motor.stop()

    def set_speed(self, left_speed: float, right_speed: float) -> None:
        self.left_speed = max(-1.0, min(1.0, float(left_speed)))
        self.right_speed = max(-1.0, min(1.0, float(right_speed)))
        self._set_one(self.left, self.left_speed)
        self._set_one(self.right, self.right_speed)

    def stop(self) -> None:
        self.set_speed(0.0, 0.0)

    def close(self) -> None:
        self.stop()
        self.left.close()
        self.right.close()

    def status(self, event: str, request_id: str | None = None, error: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "device_id": SETTINGS.device_id,
            "service": "motors",
            "event": event,
            "timestamp": utc_now(),
            "left_speed": self.left_speed,
            "right_speed": self.right_speed,
        }
        if request_id:
            payload["request_id"] = request_id
        if error:
            payload["error"] = error
        return payload


controller: MotorController | None = None


def handle_stop(signum: int, frame: Any) -> None:
    stop_event.set()


def sleep_until_done(duration_seconds: float) -> None:
    deadline = time.monotonic() + duration_seconds
    while not stop_event.is_set() and time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.05, remaining))


def on_connect(client, userdata, flags, reason_code, properties=None) -> None:
    if not reason_ok(reason_code):
        return

    client.subscribe(topic("commands", "motors"))
    publish_json(client, topic("events"), {"service": "motors", "event": "connected", "timestamp": utc_now()})
    if controller:
        publish_json(client, topic("status", "motors"), controller.status("ready"), retain=True)


def on_message(client, userdata, message) -> None:
    try:
        commands.put(decode_json(message.payload))
    except Exception as exc:
        publish_json(
            client,
            topic("status", "motors"),
            {
                "device_id": SETTINGS.device_id,
                "service": "motors",
                "event": "error",
                "timestamp": utc_now(),
                "error": str(exc),
            },
            retain=True,
        )


def run_command(client, command: dict[str, Any]) -> float | None:
    if controller is None:
        return None

    request_id = command.get("request_id")
    try:
        left_speed = float(command["left_speed"])
        right_speed = float(command["right_speed"])
        duration_ms = command.get("duration_ms")
        hold_ms = command.get("hold_ms")

        controller.set_speed(left_speed, right_speed)
        publish_json(client, topic("status", "motors"), controller.status("running", request_id=request_id), retain=True)

        if hold_ms is not None:
            return time.monotonic() + float(hold_ms) / 1000.0

        if duration_ms is not None:
            sleep_until_done(float(duration_ms) / 1000.0)
            controller.stop()
            publish_json(client, topic("status", "motors"), controller.status("stopped", request_id=request_id), retain=True)
    except Exception as exc:
        controller.stop()
        publish_json(
            client,
            topic("status", "motors"),
            controller.status("error", request_id=request_id, error=str(exc)),
            retain=True,
        )
    return None


def main() -> None:
    global controller

    signal.signal(signal.SIGINT, handle_stop)
    signal.signal(signal.SIGTERM, handle_stop)

    controller = MotorController()
    client = make_client("motors", on_connect=on_connect, on_message=on_message)
    client.connect(SETTINGS.mqtt_host, SETTINGS.mqtt_port, keepalive=60)
    client.loop_start()

    try:
        hold_until: float | None = None
        while not stop_event.is_set():
            try:
                command = commands.get(timeout=0.05)
            except queue.Empty:
                if hold_until is not None and controller is not None and time.monotonic() >= hold_until:
                    controller.stop()
                    publish_json(client, topic("status", "motors"), controller.status("stopped"), retain=True)
                    hold_until = None
                continue
            hold_until = run_command(client, command)
    finally:
        controller.close()
        publish_json(client, topic("events"), {"service": "motors", "event": "stopped", "timestamp": utc_now()})
        time.sleep(0.1)
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()
