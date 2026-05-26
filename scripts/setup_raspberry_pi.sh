#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="/opt/iot_mqtt_services"
MQTT_HOST=""
MQTT_PORT="1883"
DEVICE_ID="raspi-01"
SERVICE_USER=""
SKIP_APT="false"
SKIP_INTERFACES="false"
START_SERVICES="true"
ENABLE_BLUETOOTH_CONTROLLER="false"

usage() {
  cat <<USAGE
Usage:
  sudo bash scripts/setup_raspberry_pi.sh --mqtt-host <PC_IP> [options]

Options:
  --mqtt-host <host>       MQTT broker host/IP on the PC. Required.
  --mqtt-port <port>       MQTT broker port. Default: 1883.
  --device-id <id>         Device id for MQTT topics. Default: raspi-01.
  --project-dir <path>     Install directory. Default: /opt/iot_mqtt_services.
  --user <user>            Linux user for systemd services. Default: sudo user or UID 1000.
  --skip-apt               Do not run apt-get install.
  --skip-interfaces        Do not enable I2C/SPI with raspi-config.
  --enable-bluetooth-controller
                           Enable Raspberry Pi BlueZ gamepad service.
  --no-start               Enable services but do not start/restart them now.
  -h, --help               Show this help.
USAGE
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mqtt-host)
      MQTT_HOST="${2:-}"
      shift 2
      ;;
    --mqtt-port)
      MQTT_PORT="${2:-}"
      shift 2
      ;;
    --device-id)
      DEVICE_ID="${2:-}"
      shift 2
      ;;
    --project-dir)
      PROJECT_DIR="${2:-}"
      shift 2
      ;;
    --user)
      SERVICE_USER="${2:-}"
      shift 2
      ;;
    --skip-apt)
      SKIP_APT="true"
      shift
      ;;
    --skip-interfaces)
      SKIP_INTERFACES="true"
      shift
      ;;
    --enable-bluetooth-controller)
      ENABLE_BLUETOOTH_CONTROLLER="true"
      shift
      ;;
    --no-start)
      START_SERVICES="false"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage
      exit 1
      ;;
  esac
done

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run this script with sudo." >&2
  exit 1
fi

if [[ -z "$MQTT_HOST" ]]; then
  echo "--mqtt-host is required. Example: --mqtt-host 192.168.1.100" >&2
  exit 1
fi

detect_service_user() {
  if [[ -n "$SERVICE_USER" ]]; then
    echo "$SERVICE_USER"
    return
  fi

  if [[ -n "${SUDO_USER:-}" && "${SUDO_USER:-}" != "root" ]]; then
    echo "$SUDO_USER"
    return
  fi

  getent passwd 1000 | cut -d: -f1 || echo "pi"
}

set_env_value() {
  local file="$1"
  local key="$2"
  local value="$3"

  if grep -q "^${key}=" "$file"; then
    sed -i "s|^${key}=.*|${key}=${value}|" "$file"
  else
    printf '%s=%s\n' "$key" "$value" >> "$file"
  fi
}

SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_USER="$(detect_service_user)"
SERVICE_DIR="$PROJECT_DIR/raspberry_pi/systemd"
VENV_DIR="$PROJECT_DIR/raspberry_pi/.venv"
ENV_FILE="/etc/iot-device.env"

echo "Installing IoT services for Raspberry Pi"
echo "Source:      $SOURCE_DIR"
echo "Target:      $PROJECT_DIR"
echo "Service user:$SERVICE_USER"
echo "MQTT:        $MQTT_HOST:$MQTT_PORT"
echo "Device ID:   $DEVICE_ID"
echo "Pi Bluetooth controller service: $ENABLE_BLUETOOTH_CONTROLLER"

if [[ "$SKIP_APT" != "true" ]]; then
  apt-get update
  apt-get install -y \
    python3 \
    python3-dev \
    python3-pip \
    python3-venv \
    build-essential \
    bluez \
    i2c-tools

  apt-get install -y libgpiod2 || apt-get install -y libgpiod3 || true
fi

if [[ "$SKIP_INTERFACES" != "true" ]]; then
  if command -v raspi-config >/dev/null 2>&1; then
    raspi-config nonint do_i2c 0
    raspi-config nonint do_spi 0
  else
    echo "raspi-config not found. Enable I2C and SPI manually if hardware is not visible."
  fi
fi

mkdir -p "$PROJECT_DIR"

if [[ "$SOURCE_DIR" != "$PROJECT_DIR" ]]; then
  if command -v rsync >/dev/null 2>&1; then
    rsync -a \
      --exclude ".venv" \
      --exclude "__pycache__" \
      "$SOURCE_DIR"/ "$PROJECT_DIR"/
  else
    cp -a "$SOURCE_DIR"/. "$PROJECT_DIR"/
    find "$PROJECT_DIR" -type d -name "__pycache__" -prune -exec rm -rf {} +
  fi
fi

python3 -m venv "$VENV_DIR"
"$VENV_DIR/bin/python" -m pip install --upgrade pip setuptools wheel
"$VENV_DIR/bin/python" -m pip install -r "$PROJECT_DIR/raspberry_pi/requirements.txt"

if [[ ! -f "$ENV_FILE" ]]; then
  cp "$PROJECT_DIR/raspberry_pi/iot-device.env.example" "$ENV_FILE"
else
  cp "$ENV_FILE" "${ENV_FILE}.bak.$(date +%Y%m%d%H%M%S)"
fi

set_env_value "$ENV_FILE" "DEVICE_ID" "$DEVICE_ID"
set_env_value "$ENV_FILE" "MQTT_HOST" "$MQTT_HOST"
set_env_value "$ENV_FILE" "MQTT_PORT" "$MQTT_PORT"
if [[ "$ENABLE_BLUETOOTH_CONTROLLER" == "true" ]]; then
  set_env_value "$ENV_FILE" "BLUETOOTH_CONTROLLER_AUTO_CONNECT" "true"
else
  set_env_value "$ENV_FILE" "BLUETOOTH_CONTROLLER_AUTO_CONNECT" "false"
fi

if id "$SERVICE_USER" >/dev/null 2>&1; then
  for group in gpio i2c spi input bluetooth; do
    if getent group "$group" >/dev/null 2>&1; then
      usermod -aG "$group" "$SERVICE_USER" || true
    fi
  done
  chown -R "$SERVICE_USER":"$SERVICE_USER" "$PROJECT_DIR"
else
  echo "User '$SERVICE_USER' does not exist. Services may fail until the user is corrected."
fi

cp "$SERVICE_DIR"/iot-*.service /etc/systemd/system/
sed -i "s|/opt/iot_mqtt_services|$PROJECT_DIR|g" /etc/systemd/system/iot-*.service
sed -i "s|^User=.*|User=$SERVICE_USER|g" /etc/systemd/system/iot-*.service

systemctl daemon-reload
systemctl enable iot-telemetry.service iot-servo.service iot-motors.service iot-display.service
if [[ "$ENABLE_BLUETOOTH_CONTROLLER" == "true" ]]; then
  systemctl enable iot-bluetooth-controller.service
else
  systemctl disable --now iot-bluetooth-controller.service 2>/dev/null || true
fi

if [[ "$START_SERVICES" == "true" ]]; then
  systemctl restart iot-telemetry.service iot-servo.service iot-motors.service iot-display.service
  if [[ "$ENABLE_BLUETOOTH_CONTROLLER" == "true" ]]; then
    systemctl restart iot-bluetooth-controller.service
    systemctl --no-pager --full status iot-telemetry.service iot-servo.service iot-motors.service iot-display.service iot-bluetooth-controller.service || true
  else
    systemctl --no-pager --full status iot-telemetry.service iot-servo.service iot-motors.service iot-display.service || true
  fi
else
  echo "Services enabled but not started because --no-start was used."
fi

echo
echo "Done."
echo "Config: $ENV_FILE"
echo "Logs:"
echo "  journalctl -u iot-telemetry -f"
echo "  journalctl -u iot-servo -f"
echo "  journalctl -u iot-motors -f"
echo "  journalctl -u iot-display -f"
if [[ "$ENABLE_BLUETOOTH_CONTROLLER" == "true" ]]; then
  echo "  journalctl -u iot-bluetooth-controller -f"
fi
echo
echo "If I2C/SPI were just enabled, reboot Raspberry Pi once:"
echo "  sudo reboot"
