from __future__ import annotations

import os
import socket
from dataclasses import dataclass


def env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value in (None, ""):
        return default
    return int(value, 0)


def env_optional_int(name: str) -> int | None:
    value = os.getenv(name)
    if value in (None, ""):
        return None
    return int(value, 0)


def env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value in (None, ""):
        return default
    return float(value)


def env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value in (None, ""):
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_int_list(name: str, default: list[int]) -> list[int]:
    value = os.getenv(name)
    if value in (None, ""):
        return default
    return [int(item.strip(), 0) for item in value.split(",") if item.strip()]


@dataclass(frozen=True)
class Settings:
    device_id: str = os.getenv("DEVICE_ID", socket.gethostname())
    mqtt_host: str = os.getenv("MQTT_HOST", "localhost")
    mqtt_port: int = env_int("MQTT_PORT", 1883)
    mqtt_username: str = os.getenv("MQTT_USERNAME", "")
    mqtt_password: str = os.getenv("MQTT_PASSWORD", "")
    mqtt_topic_prefix: str = os.getenv("MQTT_TOPIC_PREFIX", "iot").strip("/")

    telemetry_interval_seconds: float = env_float("TELEMETRY_INTERVAL_SECONDS", 5.0)
    bh1750_address: int = env_int("BH1750_ADDRESS", 0x23)
    bmp280_address: int = env_int("BMP280_ADDRESS", 0x77)

    pca9685_address: int = env_int("PCA9685_ADDRESS", 0x40)
    servo_channels: list[int] = None
    servo_min_pulse: int = env_int("SERVO_MIN_PULSE", 500)
    servo_max_pulse: int = env_int("SERVO_MAX_PULSE", 2500)
    servo_actuation_range: int = env_int("SERVO_ACTUATION_RANGE", 180)
    servo_center_on_exit: bool = env_bool("SERVO_CENTER_ON_EXIT", True)
    servo_home_angle: float = env_float("SERVO_HOME_ANGLE", 90.0)

    left_forward_pin: int = env_int("LEFT_FORWARD_PIN", 5)
    left_backward_pin: int = env_int("LEFT_BACKWARD_PIN", 6)
    left_enable_pin: int | None = env_optional_int("LEFT_ENABLE_PIN")
    right_forward_pin: int = env_int("RIGHT_FORWARD_PIN", 13)
    right_backward_pin: int = env_int("RIGHT_BACKWARD_PIN", 19)
    right_enable_pin: int | None = env_optional_int("RIGHT_ENABLE_PIN")

    oled_width: int = env_int("OLED_WIDTH", 128)
    oled_height: int = env_int("OLED_HEIGHT", 32)
    oled_reset_pin: str = os.getenv("OLED_RESET_PIN", "D25")
    oled_dc_pin: str = os.getenv("OLED_DC_PIN", "D24")
    oled_cs_pin: str = os.getenv("OLED_CS_PIN", "D17")

    bluetooth_controller_address: str = os.getenv("BLUETOOTH_CONTROLLER_ADDRESS", "")
    bluetooth_controller_name: str = os.getenv("BLUETOOTH_CONTROLLER_NAME", "Wireless Controller")
    bluetooth_controller_auto_connect: bool = env_bool("BLUETOOTH_CONTROLLER_AUTO_CONNECT", True)
    bluetooth_controller_retry_seconds: float = env_float("BLUETOOTH_CONTROLLER_RETRY_SECONDS", 8.0)

    def __post_init__(self) -> None:
        if self.servo_channels is None:
            object.__setattr__(self, "servo_channels", env_int_list("SERVO_CHANNELS", [0, 1, 2, 3]))


SETTINGS = Settings()
