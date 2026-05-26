import gc
import machine
import network
import time
import ubinascii
import ujson

try:
    from umqtt.simple import MQTTClient
except ImportError:
    from simple_mqtt import MQTTClient

try:
    import config
except ImportError:
    class config:
        WIFI_SSID = ""
        WIFI_PASSWORD = ""
        MQTT_HOST = "192.168.0.157"
        MQTT_PORT = 1883
        MQTT_TOPIC_PREFIX = "iot"
        DEVICE_ID = "pico-joystick-01"
        JOYSTICK_X_ADC = 26
        JOYSTICK_Y_ADC = 27
        JOYSTICK_BUTTON_PIN = 15
        JOYSTICK_BUTTON_PULL_UP = True
        AUTO_CENTER = True
        CENTER_X = 32768
        CENTER_Y = 32768
        INVERT_X = False
        INVERT_Y = True
        DEADZONE = 0.05
        PUBLISH_INTERVAL_MS = 100
        STATUS_INTERVAL_MS = 2000
        CHANGE_THRESHOLD = 0.03


DEVICE_ID = config.DEVICE_ID
PREFIX = config.MQTT_TOPIC_PREFIX.strip("/")
CLIENT_ID = "{}-{}".format(DEVICE_ID, ubinascii.hexlify(machine.unique_id()).decode())

TOPIC_TELEMETRY = "{}/{}/telemetry".format(PREFIX, DEVICE_ID)
TOPIC_EVENTS = "{}/{}/events".format(PREFIX, DEVICE_ID)
TOPIC_STATUS = "{}/{}/status/joystick".format(PREFIX, DEVICE_ID)
TOPIC_COMMANDS = "{}/{}/commands/joystick".format(PREFIX, DEVICE_ID)

led = None
try:
    led = machine.Pin("LED", machine.Pin.OUT)
except Exception:
    pass

x_adc = machine.ADC(config.JOYSTICK_X_ADC)
y_adc = machine.ADC(config.JOYSTICK_Y_ADC)
button_pull = machine.Pin.PULL_UP if config.JOYSTICK_BUTTON_PULL_UP else machine.Pin.PULL_DOWN
button = machine.Pin(config.JOYSTICK_BUTTON_PIN, machine.Pin.IN, button_pull)


def led_write(value):
    if led is not None:
        led.value(1 if value else 0)


def millis():
    return time.ticks_ms()


def topic(value):
    return value.encode()


def payload(data):
    return ujson.dumps(data)


def publish(client, mqtt_topic, data, retain=False):
    client.publish(topic(mqtt_topic), payload(data).encode(), retain=retain)


def blink(count, delay_ms=80):
    for _ in range(count):
        led_write(True)
        time.sleep_ms(delay_ms)
        led_write(False)
        time.sleep_ms(delay_ms)


def wifi_connect():
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    if wlan.isconnected():
        return wlan

    print("wifi connecting:", config.WIFI_SSID)
    wlan.connect(config.WIFI_SSID, config.WIFI_PASSWORD)
    deadline = millis() + 20000
    while not wlan.isconnected():
        led_write((millis() // 250) % 2)
        if time.ticks_diff(deadline, millis()) <= 0:
            raise RuntimeError("WiFi connection timeout")
        time.sleep_ms(100)

    led_write(True)
    print("wifi connected:", wlan.ifconfig())
    return wlan


def mqtt_connect():
    client = MQTTClient(
        CLIENT_ID,
        config.MQTT_HOST,
        port=config.MQTT_PORT,
        keepalive=30,
    )
    client.set_callback(on_command)
    client.connect()
    client.subscribe(topic(TOPIC_COMMANDS))
    publish(client, TOPIC_EVENTS, {"service": "joystick", "event": "connected", "ip": network.WLAN(network.STA_IF).ifconfig()[0]})
    return client


def calibrate(samples=40):
    if not config.AUTO_CENTER:
        return int(config.CENTER_X), int(config.CENTER_Y)
    total_x = 0
    total_y = 0
    for _ in range(samples):
        total_x += x_adc.read_u16()
        total_y += y_adc.read_u16()
        time.sleep_ms(10)
    center_x = total_x // samples
    center_y = total_y // samples
    print("joystick center:", center_x, center_y)
    return center_x, center_y


center_x, center_y = calibrate()


def normalize(raw, center, invert=False):
    if raw >= center:
        denominator = max(1, 65535 - center)
        value = (raw - center) / denominator
    else:
        denominator = max(1, center)
        value = -((center - raw) / denominator)

    if invert:
        value = -value
    if abs(value) < config.DEADZONE:
        value = 0.0
    return max(-1.0, min(1.0, value))


def read_joystick():
    raw_x = x_adc.read_u16()
    raw_y = y_adc.read_u16()
    pressed = button.value() == 0 if config.JOYSTICK_BUTTON_PULL_UP else button.value() == 1
    x = normalize(raw_x, center_x, config.INVERT_X)
    y = normalize(raw_y, center_y, config.INVERT_Y)
    return {
        "device_id": DEVICE_ID,
        "service": "joystick",
        "raw_x": raw_x,
        "raw_y": raw_y,
        "x": round(x, 3),
        "y": round(y, 3),
        "button": pressed,
        "uptime_ms": millis(),
    }


def changed(current, previous):
    if previous is None:
        return True
    if current["button"] != previous["button"]:
        return True
    return (
        abs(current["x"] - previous["x"]) >= config.CHANGE_THRESHOLD
        or abs(current["y"] - previous["y"]) >= config.CHANGE_THRESHOLD
    )


def on_command(command_topic, command_payload):
    global center_x, center_y
    try:
        command = ujson.loads(command_payload.decode())
    except Exception as exc:
        print("bad command:", exc)
        return

    action = command.get("action")
    if action == "led":
        led_write(bool(command.get("value", True)))
    elif action == "blink":
        blink(int(command.get("count", 3)))
    elif action == "calibrate":
        center_x, center_y = calibrate()
    elif action == "reset":
        machine.reset()


def main():
    wlan = None
    client = None
    last_payload = None
    last_publish = 0
    last_status = 0

    while True:
        try:
            if wlan is None or not wlan.isconnected():
                wlan = wifi_connect()
            if client is None:
                client = mqtt_connect()
                blink(2)

            client.check_msg()
            data = read_joystick()
            now = millis()

            should_publish = time.ticks_diff(now, last_publish) >= config.PUBLISH_INTERVAL_MS
            should_update_status = changed(data, last_payload)

            if should_publish:
                publish(client, TOPIC_TELEMETRY, data)
                if should_update_status:
                    publish(client, TOPIC_STATUS, data, retain=True)
                    last_payload = data
                last_publish = now

            if time.ticks_diff(now, last_status) >= config.STATUS_INTERVAL_MS:
                publish(client, TOPIC_STATUS, data, retain=True)
                last_payload = data
                last_status = now
                client.ping()
                gc.collect()

            time.sleep_ms(20)
        except Exception as exc:
            print("loop error:", exc)
            led_write(False)
            try:
                if client:
                    publish(client, TOPIC_EVENTS, {"service": "joystick", "event": "error", "error": str(exc)})
                    client.disconnect()
            except Exception:
                pass
            client = None
            time.sleep(3)


main()
