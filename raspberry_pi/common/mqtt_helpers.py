from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Callable

import paho.mqtt.client as mqtt

from .settings import SETTINGS


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def topic(*parts: str) -> str:
    clean_parts = [SETTINGS.mqtt_topic_prefix, SETTINGS.device_id]
    clean_parts.extend(part.strip("/") for part in parts if part)
    return "/".join(clean_parts)


def make_client(
    service_name: str,
    on_connect: Callable[..., None] | None = None,
    on_message: Callable[..., None] | None = None,
) -> mqtt.Client:
    client_id = f"{SETTINGS.device_id}-{service_name}"
    try:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    except (AttributeError, TypeError):
        client = mqtt.Client(client_id=client_id)

    if SETTINGS.mqtt_username:
        client.username_pw_set(SETTINGS.mqtt_username, SETTINGS.mqtt_password)

    if on_connect:
        client.on_connect = on_connect
    if on_message:
        client.on_message = on_message

    return client


def reason_ok(reason_code: Any) -> bool:
    if hasattr(reason_code, "is_failure"):
        return not reason_code.is_failure
    try:
        return int(reason_code) == 0
    except (TypeError, ValueError):
        return str(reason_code).lower() in {"0", "success"}


def publish_json(client: mqtt.Client, mqtt_topic: str, payload: dict[str, Any], retain: bool = False) -> None:
    message = json.dumps(payload, separators=(",", ":"))
    client.publish(mqtt_topic, message, qos=0, retain=retain)


def decode_json(payload: bytes) -> dict[str, Any]:
    data = json.loads(payload.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("MQTT payload must be a JSON object")
    return data
