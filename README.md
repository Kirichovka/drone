# Local MQTT IoT services

Эта папка разделяет проект на отдельные сервисы:

- `broker/` - MQTT broker для ПК через Eclipse Mosquitto.
- `pc_server/` - локальный FastAPI-сервер на ПК. Он одновременно подписчик MQTT и publisher команд для устройств.
- `raspberry_pi/telemetry_service/` - сервис Raspberry Pi, который публикует данные датчиков в MQTT.
- `raspberry_pi/servo_service/` - отдельный сервис управления сервами через PCA9685.
- `raspberry_pi/motor_service/` - отдельный сервис управления моторами через GPIO.
- `raspberry_pi/display_service/` - отдельный сервис OLED-дисплея, по умолчанию показывает изображение дрона.
- `raspberry_pi/systemd/` - unit-файлы, чтобы запускать сервисы на Raspberry Pi автоматически.
- `pico_w2/` - MicroPython-программа для Raspberry Pi Pico W/W2 с проводным аналоговым джойстиком и MQTT.
- `pico_w2_bluetooth/` - C/C++ прошивка Pico SDK + BTstack: Bluetooth-геймпад подключается прямо к Pico W2, а Pico публикует стики в MQTT.

## MQTT схема

ПК играет две роли:

1. MQTT broker: принимает сообщения от Raspberry Pi и раздает их подписчикам.
2. Локальный subscriber/API: слушает устройства и отправляет команды обратно.

Топики:

```text
iot/<device_id>/telemetry
iot/<device_id>/events
iot/<device_id>/status/servo
iot/<device_id>/status/motors
iot/<device_id>/status/display
iot/<device_id>/status/joystick
iot/<device_id>/commands/servo
iot/<device_id>/commands/motors
iot/<device_id>/commands/display
iot/<device_id>/commands/joystick
```

Пример команды серве:

```json
{"channel": 0, "angle": 90}
```

Каждая серва управляется отдельно по номеру канала. Для всех серв сразу:

```json
{"channel": "all", "angle": 90}
```

Пример команды моторам:

```json
{"left_speed": 0.5, "right_speed": 0.5, "duration_ms": 1000}
```

`left_speed` и `right_speed` принимают значения от `-1.0` до `1.0`.

Pico W/W2 с джойстиком публикует:

```json
{"service":"joystick","x":0.25,"y":0.8,"button":false,"raw_x":42000,"raw_y":12000}
```

ПК автоматически роутит `pico-joystick-01` в моторы `raspi-01`:

```text
pico-joystick-01/telemetry -> raspi-01/commands/motors
```

Ось `y` - газ вперед/назад, ось `x` - поворот. Кнопка джойстика отправляет стоп.

Примеры команд OLED-дисплею:

```json
{"action": "default"}
{"action": "clear"}
{"action": "text", "text": "Hello drone", "center": true}
{"action": "image", "image_base64": "..."}
```

Беспроводной режим по умолчанию такой:

```text
Bluetooth-геймпад -> Pico W2 -> Wi-Fi/MQTT -> PC bridge -> Raspberry Pi motors
```

Pico публикует те же поля, что и проводной джойстик:

```json
{"service":"joystick","mode":"bluetooth_hid","x":0.25,"y":0.8,"button":false}
```

ПК запоминает Bluetooth-адрес контроллера и при запуске `IoTLauncher.exe` временно отпускает его со стороны Windows, чтобы Pico успела подключиться к нему как Bluetooth HID host. Для этого в конфиге стоит:

```json
"bluetooth_controller_target": "pico",
"pico_firmware_mode": "bluetooth"
```

Ручная сборка и заливка беспроводной прошивки Pico:

```powershell
cd iot_mqtt_services
.\scripts\build_pico_w2_bluetooth.ps1
```

Для первого подключения включи режим pairing на геймпаде перед запуском Pico. Для `Wireless Controller` / DualShock 4 обычно нужно держать `Share + PS`, пока индикатор быстро мигает.

Старый режим подключения геймпада к Raspberry Pi через BlueZ оставлен как fallback. Для него выставь `"bluetooth_controller_target": "raspberry_pi"` и используй:

```powershell
.\scripts\handoff_bluetooth_controller.ps1 -NoDisconnect
```

## Запуск на ПК

Самый простой вариант - Docker Compose из этой папки:

```powershell
cd iot_mqtt_services
docker compose up --build
```

После запуска:

- MQTT broker: `localhost:1883`
- Control UI: `http://localhost:8000`
- HTTP API: `http://localhost:8000/docs`
- Swagger UI: `http://localhost:8000/docs`

Если Mosquitto уже установлен локально, можно запустить только API:

```powershell
cd iot_mqtt_services
.\scripts\start_pc.ps1
```

## Автоматическая установка на Raspberry Pi

Сначала запусти broker и API на ПК:

```powershell
cd iot_mqtt_services
docker compose up -d --build
```

Потом узнай IP ПК через `ipconfig`, например `192.168.1.100`.

Из PowerShell на ПК можно одной командой скопировать проект на Raspberry Pi, установить зависимости и включить сервисы:

```powershell
cd iot_mqtt_services
.\scripts\deploy_to_pi.ps1 -PiHost 192.168.1.50 -PcMqttHost 192.168.1.100
```

Где:

- `PiHost` - IP-адрес Raspberry Pi.
- `PcMqttHost` - IP-адрес ПК, на котором запущен MQTT broker.

Если хочешь, чтобы этот же скрипт поднял Docker Compose на ПК перед деплоем:

```powershell
.\scripts\deploy_to_pi.ps1 -PiHost 192.168.1.50 -PcMqttHost 192.168.1.100 -StartPcDocker
```

Если папка уже находится на Raspberry Pi, запусти установку прямо на Raspberry Pi:

```bash
cd /path/to/iot_mqtt_services
sudo bash scripts/setup_raspberry_pi.sh --mqtt-host 192.168.1.100 --device-id raspi-01
```

## Запуск одним EXE-файлом на ПК

Можно собрать Windows launcher, чтобы потом запускать все двойным кликом.

Сборка exe:

```powershell
cd iot_mqtt_services
.\scripts\build_launcher_exe.ps1
```

После сборки появятся:

- `IoTLauncher.exe` - файл для запуска двойным кликом.
- `launcher_config.json` - настройки запуска.

Обычно достаточно один раз проверить `launcher_config.json`:

```json
{
  "pi_host": "raspberrypi.local",
  "pi_user": "pi",
  "pi_password": "",
  "pc_mqtt_host": "auto"
}
```

Если `raspberrypi.local` не работает, поставь IP Raspberry Pi:

```json
{
  "pi_host": "192.168.1.50",
  "pi_user": "pi",
  "pi_password": "",
  "pc_mqtt_host": "auto"
}
```

Если хочешь, чтобы exe сам вводил пароль SSH и пароль для `sudo`, укажи пароль в `pi_password`:

```json
"pi_password": "1234"
```

Это удобно для лабораторной работы, но пароль хранится открытым текстом в `launcher_config.json`.

После этого просто запускай:

```text
IoTLauncher.exe
```

Что делает launcher:

- если Docker Desktop не запущен, пытается открыть его и дождаться Docker engine;
- поднимает MQTT broker и FastAPI на ПК через Docker Compose;
- определяет IP ПК для MQTT;
- ищет Raspberry Pi;
- синхронизирует свежий код на Raspberry Pi;
- запускает telemetry, servo, motors и display;
- если сервисов нет, копирует проект на Raspberry Pi и ставит их;
- открывает `http://localhost:8000` в браузере.

На странице управления есть:

- отдельный слайдер для каждой сервы `0`, `1`, `2`, `3`;
- кнопки для установки всех серв в `0`, `90`, `180`;
- управление OLED: текст, очистка, дефолтный дрон, загрузка любого изображения.

## Raspberry Pi Pico W/W2 + джойстик

Pico подключается к ПК по USB для питания и прошивки, но MQTT работает через Wi-Fi.

Основной беспроводной режим:

```text
Bluetooth-геймпад -> Pico W2 Bluetooth HID Host -> MQTT
```

Заливка беспроводной C/C++ прошивки:

```powershell
cd iot_mqtt_services
.\scripts\build_pico_w2_bluetooth.ps1
```

Скрипт сам берет текущий Wi-Fi с ПК, достает пароль из сохраненного Windows-профиля, выбирает IP ПК на этом же Wi-Fi, собирает UF2 и заливает его на Pico. Если Pico сейчас в MicroPython, скрипт попробует сам перевести ее в BOOTSEL. Если не получилось, зажми `BOOTSEL`, подключи Pico по USB и запусти команду снова.

Если Windows показывает старый/занятый COM-порт или Pico вообще не отображается как present-устройство, первый переход на C/C++ Bluetooth-прошивку может потребовать ручного `BOOTSEL` один раз. После этой прошивки скрипт умеет пробовать 1200-baud reset и не зависает на занятом `COM`.

Альтернативный проводной режим с аналоговым джойстиком находится в `pico_w2/`. Подключение:

```text
VRx -> GP26 / ADC0
VRy -> GP27 / ADC1
SW  -> GP15
VCC -> 3V3
GND -> GND
```

Заливка MicroPython-программы для проводного джойстика:

```powershell
cd iot_mqtt_services
.\scripts\upload_to_pico_w2.ps1
```

Если нужно переопределить сеть вручную:

```powershell
.\scripts\upload_to_pico_w2.ps1 `
  -WifiSsid "YOUR_WIFI_NAME" `
  -WifiPassword "YOUR_WIFI_PASSWORD" `
  -MqttHost 192.168.0.157
```

После перезагрузки Pico сама подключится к Wi-Fi, к MQTT broker на ПК и начнет публиковать джойстик как устройство `pico-joystick-01`.

Для автозаливки беспроводной Pico из `IoTLauncher.exe` достаточно оставить в `launcher_config.json`:

```json
"pico_auto_deploy": true,
"pico_firmware_mode": "bluetooth",
"pico_wifi_ssid": "auto",
"pico_wifi_password": "auto",
"pico_com_port": "auto"
```

Если COM-порт занят, закрой Serial Monitor, Thonny или другое приложение, которое держит Pico.

Если SSH на Raspberry Pi просит пароль, введи его в открывшемся консольном окне. Для полностью бесшумного запуска настрой SSH-ключи.

## Запуск на Raspberry Pi

1. Скопируй папку `iot_mqtt_services` на Raspberry Pi, например в `/opt/iot_mqtt_services`.
2. Установи зависимости:

```bash
cd /opt/iot_mqtt_services/raspberry_pi
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

3. Создай конфиг:

```bash
sudo cp /opt/iot_mqtt_services/raspberry_pi/iot-device.env.example /etc/iot-device.env
sudo nano /etc/iot-device.env
```

Главное поле - `MQTT_HOST`. Там должен быть IP-адрес ПК, на котором запущен broker.

4. Для ручного запуска:

```bash
cd /opt/iot_mqtt_services/raspberry_pi
export $(grep -v '^#' /etc/iot-device.env | xargs)
PYTHONPATH=. python telemetry_service/telemetry_service.py
PYTHONPATH=. python servo_service/servo_service.py
PYTHONPATH=. python motor_service/motor_service.py
PYTHONPATH=. python display_service/display_service.py
```

5. Для запуска как systemd-сервисов:

```bash
cd /opt/iot_mqtt_services
sudo bash scripts/install_pi_services.sh
```

## API примеры

Показать последние данные устройств:

```powershell
curl http://localhost:8000/devices
```

Повернуть серву:

```powershell
curl -X POST http://localhost:8000/devices/raspi-01/servo `
  -H "Content-Type: application/json" `
  -d "{\"channel\":0,\"angle\":120}"
```

Запустить моторы вперед на 1 секунду:

```powershell
curl -X POST http://localhost:8000/devices/raspi-01/motors `
  -H "Content-Type: application/json" `
  -d "{\"left_speed\":0.7,\"right_speed\":0.7,\"duration_ms\":1000}"
```
