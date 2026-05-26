# Pico W2 Bluetooth controller firmware

This folder contains the wireless controller firmware for Raspberry Pi Pico 2 W.

Data path:

```text
Bluetooth gamepad -> Pico W2 BTstack HID Host -> Wi-Fi MQTT -> PC broker/API -> Raspberry Pi motors
```

Build and flash from Windows:

```powershell
cd iot_mqtt_services
.\scripts\build_pico_w2_bluetooth.ps1
```

The script automatically reads the current Windows Wi-Fi profile, compiles the SSID/password and PC MQTT IP into the firmware, builds `pico_w2_bt_mqtt.uf2`, and flashes it if Pico is connected.

MQTT topics:

```text
iot/pico-joystick-01/telemetry
iot/pico-joystick-01/status/joystick
iot/pico-joystick-01/status/online
iot/pico-joystick-01/events
```

Telemetry example:

```json
{"device_id":"pico-joystick-01","service":"joystick","mode":"bluetooth_hid","x":0.0,"y":1.0,"button":false}
```

For the first pairing, put the controller into Bluetooth pairing mode before powering/resetting Pico. For a `Wireless Controller` / DualShock 4 this is usually `Share + PS` until the light flashes quickly.

