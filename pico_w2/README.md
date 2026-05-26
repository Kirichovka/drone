# Pico W2 joystick firmware

This folder currently contains the MicroPython firmware for a wired analog joystick.

Current data path:

```text
Analog joystick -> Pico ADC pins -> MQTT -> PC broker/API -> Raspberry Pi motors
```

Wiring:

```text
VRx -> GP26 / ADC0
VRy -> GP27 / ADC1
SW  -> GP15
VCC -> 3V3
GND -> GND
```

The firmware publishes normalized joystick values:

```text
iot/pico-joystick-01/telemetry
iot/pico-joystick-01/status/joystick
```

Payload example:

```json
{"device_id":"pico-joystick-01","service":"joystick","raw_x":12242,"raw_y":10946,"x":0.0,"y":0.0,"button":false}
```

## Bluetooth controller note

A Bluetooth gamepad such as `Wireless Controller` / DualShock 4 is a Bluetooth HID device. Reconnecting that controller directly to Pico W2 is not the same firmware as this MicroPython ADC joystick app.

For Bluetooth gamepad -> Pico W2 -> MQTT, use the C/C++ Pico SDK firmware in `../pico_w2_bluetooth/`.

Until that C/BTstack firmware is flashed, this MicroPython folder supports only the wired analog joystick.
