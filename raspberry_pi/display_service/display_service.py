from __future__ import annotations

import base64
import io
import signal
import textwrap
import time
from threading import Event
from typing import Any

from common.mqtt_helpers import decode_json, make_client, publish_json, reason_ok, topic, utc_now
from common.settings import SETTINGS


stop_event = Event()


def decode_image_payload(value: str) -> bytes:
    if value.startswith("data:") and "," in value:
        value = value.split(",", 1)[1]
    return base64.b64decode(value)


class DisplayController:
    def __init__(self) -> None:
        import builtins
        import digitalio

        # adafruit-circuitpython-ssd1306 2.12.x can evaluate a digitalio
        # type annotation at import time on Python 3.13 without importing it.
        builtins.digitalio = digitalio

        import adafruit_ssd1306
        import board
        from PIL import ImageFont

        self.ImageFont = ImageFont
        self.width = SETTINGS.oled_width
        self.height = SETTINGS.oled_height
        self.font = ImageFont.load_default()

        self.reset_pin = digitalio.DigitalInOut(getattr(board, SETTINGS.oled_reset_pin))
        self.dc_pin = digitalio.DigitalInOut(getattr(board, SETTINGS.oled_dc_pin))
        self.cs_pin = digitalio.DigitalInOut(getattr(board, SETTINGS.oled_cs_pin))

        self.oled = adafruit_ssd1306.SSD1306_SPI(
            self.width,
            self.height,
            board.SPI(),
            self.dc_pin,
            self.reset_pin,
            self.cs_pin,
        )
        self.clear()

    def close(self) -> None:
        self.clear()
        self.reset_pin.deinit()
        self.dc_pin.deinit()
        self.cs_pin.deinit()

    def clear(self) -> None:
        self.oled.fill(0)
        self.oled.show()

    def show_image(self, image) -> None:
        self.oled.image(image)
        self.oled.show()

    def blank_image(self):
        from PIL import Image

        return Image.new("1", (self.width, self.height), 0)

    def draw_default_drone(self) -> None:
        from PIL import ImageDraw

        image = self.blank_image()
        draw = ImageDraw.Draw(image)

        cx = self.width // 2
        cy = self.height // 2

        draw.line((cx - 42, cy - 10, cx - 12, cy - 2), fill=255, width=1)
        draw.line((cx + 12, cy - 2, cx + 42, cy - 10), fill=255, width=1)
        draw.line((cx - 42, cy + 10, cx - 12, cy + 2), fill=255, width=1)
        draw.line((cx + 12, cy + 2, cx + 42, cy + 10), fill=255, width=1)

        draw.rounded_rectangle((cx - 16, cy - 6, cx + 16, cy + 6), radius=3, outline=255, fill=0)
        draw.rectangle((cx - 5, cy - 9, cx + 5, cy - 6), outline=255, fill=0)
        draw.polygon([(cx + 16, cy - 4), (cx + 24, cy), (cx + 16, cy + 4)], outline=255, fill=0)

        for px, py in ((cx - 46, cy - 12), (cx + 46, cy - 12), (cx - 46, cy + 12), (cx + 46, cy + 12)):
            draw.ellipse((px - 9, py - 4, px + 9, py + 4), outline=255, fill=0)
            draw.line((px - 7, py, px + 7, py), fill=255)
            draw.line((px, py - 3, px, py + 3), fill=255)
            draw.ellipse((px - 2, py - 2, px + 2, py + 2), outline=255, fill=255)

        draw.text((2, 23), "DRONE", font=self.font, fill=255)
        self.show_image(image)

    def draw_text(self, text: str, center: bool = False) -> None:
        from PIL import ImageDraw

        image = self.blank_image()
        draw = ImageDraw.Draw(image)

        lines: list[str] = []
        for source_line in text.splitlines() or [""]:
            lines.extend(textwrap.wrap(source_line, width=21) or [""])
        lines = lines[:4]

        y = 0
        if center:
            y = max(0, (self.height - len(lines) * 8) // 2)

        for line in lines:
            draw.text((0, y), line, font=self.font, fill=255)
            y += 8

        self.show_image(image)

    def draw_uploaded_image(
        self,
        image_data: bytes,
        fit: str = "contain",
        threshold: int = 128,
        invert: bool = False,
    ) -> None:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(image_data)) as source:
            source = ImageOps.exif_transpose(source).convert("L")

            if invert:
                source = ImageOps.invert(source)

            if fit == "cover":
                prepared = ImageOps.fit(source, (self.width, self.height))
            elif fit == "stretch":
                prepared = source.resize((self.width, self.height))
            else:
                contained = ImageOps.contain(source, (self.width, self.height))
                prepared = Image.new("L", (self.width, self.height), 0)
                x = (self.width - contained.width) // 2
                y = (self.height - contained.height) // 2
                prepared.paste(contained, (x, y))

            mono = prepared.point(lambda pixel: 255 if pixel >= threshold else 0, mode="1")
            self.show_image(mono)

    def apply(self, command: dict[str, Any]) -> dict[str, Any]:
        action = str(command.get("action", "default")).lower()

        if action == "default":
            self.draw_default_drone()
        elif action == "clear":
            self.clear()
        elif action == "text":
            self.draw_text(str(command.get("text", "")), center=bool(command.get("center", False)))
        elif action == "image":
            image_base64 = command.get("image_base64")
            if not image_base64:
                raise ValueError("image_base64 is required for image action")
            self.draw_uploaded_image(
                decode_image_payload(str(image_base64)),
                fit=str(command.get("fit", "contain")),
                threshold=int(command.get("threshold", 128)),
                invert=bool(command.get("invert", False)),
            )
        else:
            raise ValueError(f"Unknown display action: {action}")

        return self.status("applied", action=action, request_id=command.get("request_id"))

    def status(
        self,
        event: str,
        action: str | None = None,
        request_id: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "device_id": SETTINGS.device_id,
            "service": "display",
            "event": event,
            "timestamp": utc_now(),
            "width": self.width,
            "height": self.height,
        }
        if action:
            payload["action"] = action
        if request_id:
            payload["request_id"] = request_id
        if error:
            payload["error"] = error
        return payload


controller: DisplayController | None = None


def handle_stop(signum: int, frame: Any) -> None:
    stop_event.set()


def on_connect(client, userdata, flags, reason_code, properties=None) -> None:
    if not reason_ok(reason_code):
        return

    client.subscribe(topic("commands", "display"))
    publish_json(client, topic("events"), {"service": "display", "event": "connected", "timestamp": utc_now()})
    if controller:
        publish_json(client, topic("status", "display"), controller.status("ready"), retain=True)


def on_message(client, userdata, message) -> None:
    if controller is None:
        return

    try:
        command = decode_json(message.payload)
        status = controller.apply(command)
    except Exception as exc:
        request_id = None
        try:
            request_id = decode_json(message.payload).get("request_id")
        except Exception:
            pass
        status = controller.status("error", request_id=request_id, error=str(exc))

    publish_json(client, topic("status", "display"), status, retain=True)


def main() -> None:
    global controller

    signal.signal(signal.SIGINT, handle_stop)
    signal.signal(signal.SIGTERM, handle_stop)

    controller = DisplayController()
    controller.draw_default_drone()

    client = make_client("display", on_connect=on_connect, on_message=on_message)
    client.connect(SETTINGS.mqtt_host, SETTINGS.mqtt_port, keepalive=60)
    client.loop_start()

    try:
        while not stop_event.is_set():
            stop_event.wait(0.5)
    finally:
        publish_json(client, topic("events"), {"service": "display", "event": "stopped", "timestamp": utc_now()})
        time.sleep(0.1)
        client.loop_stop()
        client.disconnect()
        if controller:
            controller.close()


if __name__ == "__main__":
    main()
