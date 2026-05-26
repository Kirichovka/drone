from __future__ import annotations

import base64
import io
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from PIL import Image, ImageOps

from .config import settings
from .mqtt_bridge import MqttBridge


bridge = MqttBridge(settings)
APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
OLED_SIZE = (128, 32)
FAVICON_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="12" fill="#11786f"/><path d="M18 33h28M32 19v28M22 23l20 20M42 23 22 43" stroke="#fff" stroke-width="5" stroke-linecap="round"/><circle cx="32" cy="33" r="7" fill="#f6f7f4"/></svg>"""


class ServoCommand(BaseModel):
    channel: int = Field(ge=0, le=15)
    angle: float = Field(ge=0, le=180)


class ServoAllCommand(BaseModel):
    angle: float = Field(ge=0, le=180)


class ServoSweepCommand(BaseModel):
    channels: list[int] = Field(default_factory=lambda: [0, 1, 2, 3])
    angles: list[float] = Field(default_factory=lambda: [0, 90, 180, 90])
    delay_ms: int = Field(default=650, ge=50, le=5000)
    repeat: int = Field(default=1, ge=1, le=5)


class MotorCommand(BaseModel):
    left_speed: float = Field(ge=-1, le=1)
    right_speed: float = Field(ge=-1, le=1)
    duration_ms: int | None = Field(default=None, ge=1, le=60000)


class DisplayTextCommand(BaseModel):
    text: str = Field(default="", max_length=256)
    center: bool = False


class DisplayImageCommand(BaseModel):
    image_base64: str = Field(min_length=1)
    fit: str = Field(default="contain", pattern=r"^(contain|cover|stretch)$")
    threshold: int = Field(default=128, ge=0, le=255)
    invert: bool = False


class RawCommand(BaseModel):
    target: str = Field(min_length=1, max_length=32, pattern=r"^[a-zA-Z0-9_-]+$")
    payload: dict[str, Any] = Field(default_factory=dict)


def model_to_dict(model: BaseModel, **kwargs: Any) -> dict[str, Any]:
    if hasattr(model, "model_dump"):
        return model.model_dump(**kwargs)
    return model.dict(**kwargs)


def decode_base64_image(value: str) -> bytes:
    if value.startswith("data:") and "," in value:
        value = value.split(",", 1)[1]
    return base64.b64decode(value)


def prepare_oled_image_base64(
    image_data: bytes,
    fit: str = "contain",
    threshold: int = 128,
    invert: bool = False,
) -> str:
    try:
        with Image.open(io.BytesIO(image_data)) as source:
            source = ImageOps.exif_transpose(source).convert("L")

            if invert:
                source = ImageOps.invert(source)

            if fit == "cover":
                prepared = ImageOps.fit(source, OLED_SIZE)
            elif fit == "stretch":
                prepared = source.resize(OLED_SIZE)
            else:
                contained = ImageOps.contain(source, OLED_SIZE)
                prepared = Image.new("L", OLED_SIZE, 0)
                x = (OLED_SIZE[0] - contained.width) // 2
                y = (OLED_SIZE[1] - contained.height) // 2
                prepared.paste(contained, (x, y))

            mono = prepared.point(lambda pixel: 255 if pixel >= threshold else 0, mode="1")
            output = io.BytesIO()
            mono.save(output, format="PNG")
            return base64.b64encode(output.getvalue()).decode("ascii")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Cannot prepare image for OLED: {exc}") from exc


@asynccontextmanager
async def lifespan(app: FastAPI):
    bridge.start()
    try:
        yield
    finally:
        bridge.stop()


app = FastAPI(title="Local IoT MQTT Server", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    return Response(
        content=FAVICON_SVG,
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "mqtt_connected": bridge.connected}


@app.get("/devices")
def list_devices() -> dict[str, Any]:
    return bridge.devices()


@app.get("/devices/{device_id}")
def get_device(device_id: str) -> dict[str, Any]:
    device = bridge.device(device_id)
    if not device:
        return {
            "device_id": device_id,
            "known": False,
            "last_seen": None,
            "telemetry": {},
            "status": {},
            "events": [],
            "message": "Waiting for the device to publish MQTT data",
        }
    return device


@app.post("/devices/{device_id}/servo")
def send_servo_command(device_id: str, command: ServoCommand) -> dict[str, Any]:
    return bridge.publish_command(device_id, "servo", model_to_dict(command))


@app.post("/devices/{device_id}/servo/all")
def send_all_servo_command(device_id: str, command: ServoAllCommand) -> dict[str, Any]:
    return bridge.publish_command(device_id, "servo", {"channel": "all", "angle": command.angle})


@app.post("/devices/{device_id}/servo/sweep")
def send_servo_sweep_command(device_id: str, command: ServoSweepCommand) -> dict[str, Any]:
    payload = model_to_dict(command)
    payload["action"] = "sweep"
    return bridge.publish_command(device_id, "servo", payload)


@app.post("/devices/{device_id}/motors")
def send_motor_command(device_id: str, command: MotorCommand) -> dict[str, Any]:
    return bridge.publish_command(device_id, "motors", model_to_dict(command, exclude_none=True))


@app.post("/devices/{device_id}/display/default")
def display_default(device_id: str) -> dict[str, Any]:
    return bridge.publish_command(device_id, "display", {"action": "default"})


@app.post("/devices/{device_id}/display/clear")
def display_clear(device_id: str) -> dict[str, Any]:
    return bridge.publish_command(device_id, "display", {"action": "clear"})


@app.post("/devices/{device_id}/display/text")
def display_text(device_id: str, command: DisplayTextCommand) -> dict[str, Any]:
    return bridge.publish_command(device_id, "display", {"action": "text", **model_to_dict(command)})


@app.post("/devices/{device_id}/display/image-json")
def display_image_json(device_id: str, command: DisplayImageCommand) -> dict[str, Any]:
    image_base64 = prepare_oled_image_base64(
        decode_base64_image(command.image_base64),
        fit=command.fit,
        threshold=command.threshold,
        invert=command.invert,
    )
    return bridge.publish_command(
        device_id,
        "display",
        {
            "action": "image",
            "image_base64": image_base64,
            "fit": "stretch",
            "threshold": 128,
            "invert": False,
        },
    )


@app.post("/devices/{device_id}/display/image")
async def display_image_upload(
    device_id: str,
    image: UploadFile = File(...),
    fit: str = "contain",
    threshold: int = 128,
    invert: bool = False,
) -> dict[str, Any]:
    if fit not in {"contain", "cover", "stretch"}:
        raise HTTPException(status_code=400, detail="fit must be contain, cover, or stretch")
    if threshold < 0 or threshold > 255:
        raise HTTPException(status_code=400, detail="threshold must be between 0 and 255")

    image_data = await image.read()
    if len(image_data) > 8 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Image is too large")

    image_base64 = prepare_oled_image_base64(image_data, fit=fit, threshold=threshold, invert=invert)
    return bridge.publish_command(
        device_id,
        "display",
        {
            "action": "image",
            "image_base64": image_base64,
            "fit": "stretch",
            "threshold": 128,
            "invert": False,
            "filename": image.filename,
        },
    )


@app.post("/devices/{device_id}/raw-command")
def send_raw_command(device_id: str, command: RawCommand) -> dict[str, Any]:
    return bridge.publish_command(device_id, command.target, command.payload)
