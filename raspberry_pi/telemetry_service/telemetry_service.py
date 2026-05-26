from __future__ import annotations

import signal
import time
from threading import Event
from typing import Any

from common.mqtt_helpers import make_client, publish_json, reason_ok, topic, utc_now
from common.settings import SETTINGS


stop_event = Event()


class SensorReader:
    def __init__(self) -> None:
        import board
        import busio
        import adafruit_bh1750
        import adafruit_bmp280

        self.i2c = busio.I2C(board.SCL, board.SDA)
        self.light_sensor = None
        self.light_init_error = None
        self.bmp280 = None
        self.bmp280_init_error = None

        try:
            self.light_sensor = adafruit_bh1750.BH1750(self.i2c, address=SETTINGS.bh1750_address)
        except Exception as exc:
            self.light_init_error = str(exc)

        try:
            self.bmp280 = adafruit_bmp280.Adafruit_BMP280_I2C(self.i2c, address=SETTINGS.bmp280_address)
        except Exception as exc:
            self.bmp280_init_error = str(exc)

    def read(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "device_id": SETTINGS.device_id,
            "service": "telemetry",
            "timestamp": utc_now(),
        }

        try:
            if self.light_sensor is None:
                raise RuntimeError(self.light_init_error or "BH1750 is not initialized")
            data["light_lux"] = round(float(self.light_sensor.lux), 2)
        except Exception as exc:
            data["light_error"] = str(exc)

        try:
            if self.bmp280 is None:
                raise RuntimeError(self.bmp280_init_error or "BMP280 is not initialized")
            data["temperature_c"] = round(float(self.bmp280.temperature), 2)
        except Exception as exc:
            data["temperature_error"] = str(exc)

        try:
            if self.bmp280 is None:
                raise RuntimeError(self.bmp280_init_error or "BMP280 is not initialized")
            data["pressure_hpa"] = round(float(self.bmp280.pressure), 2)
        except Exception as exc:
            data["pressure_error"] = str(exc)

        return data


def handle_stop(signum: int, frame: Any) -> None:
    stop_event.set()


def on_connect(client, userdata, flags, reason_code, properties=None) -> None:
    if reason_ok(reason_code):
        publish_json(
            client,
            topic("events"),
            {"service": "telemetry", "event": "connected", "timestamp": utc_now()},
        )


def main() -> None:
    signal.signal(signal.SIGINT, handle_stop)
    signal.signal(signal.SIGTERM, handle_stop)

    reader = SensorReader()
    client = make_client("telemetry", on_connect=on_connect)
    client.connect(SETTINGS.mqtt_host, SETTINGS.mqtt_port, keepalive=60)
    client.loop_start()

    try:
        while not stop_event.is_set():
            publish_json(client, topic("telemetry"), reader.read())
            stop_event.wait(SETTINGS.telemetry_interval_seconds)
    finally:
        publish_json(
            client,
            topic("events"),
            {"service": "telemetry", "event": "stopped", "timestamp": utc_now()},
        )
        time.sleep(0.1)
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()
