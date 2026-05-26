from __future__ import annotations

import os
from dataclasses import dataclass


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value in (None, ""):
        return default
    return int(value)


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value in (None, ""):
        return default
    return float(value)


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value in (None, ""):
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    mqtt_host: str = os.getenv("MQTT_HOST", "localhost")
    mqtt_port: int = _env_int("MQTT_PORT", 1883)
    mqtt_username: str = os.getenv("MQTT_USERNAME", "")
    mqtt_password: str = os.getenv("MQTT_PASSWORD", "")
    mqtt_topic_prefix: str = os.getenv("MQTT_TOPIC_PREFIX", "iot").strip("/")
    server_host: str = os.getenv("SERVER_HOST", "0.0.0.0")
    server_port: int = _env_int("SERVER_PORT", 8000)

    joystick_to_motors_enabled: bool = _env_bool("JOYSTICK_TO_MOTORS_ENABLED", True)
    joystick_source_device: str = os.getenv("JOYSTICK_SOURCE_DEVICE", "pico-joystick-01")
    joystick_target_device: str = os.getenv("JOYSTICK_TARGET_DEVICE", "raspi-01")
    joystick_deadzone: float = _env_float("JOYSTICK_DEADZONE", 0.12)
    joystick_command_interval_ms: int = _env_int("JOYSTICK_COMMAND_INTERVAL_MS", 120)
    joystick_hold_ms: int = _env_int("JOYSTICK_HOLD_MS", 450)
    joystick_button_stops: bool = _env_bool("JOYSTICK_BUTTON_STOPS", True)
    bluetooth_controller_source_device: str = os.getenv("BLUETOOTH_CONTROLLER_SOURCE_DEVICE", "raspi-01")
    bluetooth_controller_status_key: str = os.getenv("BLUETOOTH_CONTROLLER_STATUS_KEY", "controller")


settings = Settings()
