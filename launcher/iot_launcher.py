from __future__ import annotations

import argparse
import ipaddress
import json
import os
import shutil
import shlex
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

try:
    import paramiko
except ImportError:
    paramiko = None


DEFAULT_CONFIG: dict[str, Any] = {
    "pi_host": "raspberrypi.local",
    "pi_user": "pi",
    "pi_password": "",
    "device_id": "raspi-01",
    "pc_mqtt_host": "auto",
    "mqtt_port": 1883,
    "api_url": "http://localhost:8000/",
    "start_pc_docker": True,
    "auto_start_docker_desktop": True,
    "docker_start_timeout_seconds": 180,
    "setup_pi_if_missing": True,
    "sync_pi_on_start": True,
    "skip_pi_apt_on_sync": True,
    "skip_pi_interfaces_on_sync": True,
    "restart_pi_services": True,
    "open_browser": True,
    "scan_subnet_for_ssh": True,
    "keep_console_open": True,
    "pico_enabled": True,
    "pico_auto_deploy": True,
    "pico_firmware_mode": "bluetooth",
    "pico_flash_on_start": True,
    "pico_install_build_dependencies": False,
    "pico_com_port": "auto",
    "pico_wifi_ssid": "auto",
    "pico_wifi_password": "auto",
    "pico_device_id": "pico-joystick-01",
    "pico_topic_prefix": "iot",
    "pico_joystick_x_adc": 26,
    "pico_joystick_y_adc": 27,
    "pico_joystick_button_pin": 15,
    "bluetooth_controller_enabled": True,
    "bluetooth_controller_target": "pico",
    "bluetooth_controller_auto_handoff": True,
    "bluetooth_controller_address": "auto",
    "bluetooth_controller_name": "Wireless Controller",
    "bluetooth_controller_reenable_after_seconds": 45,
    "bluetooth_controller_pair_on_handoff": False,
}

SERVICE_NAMES = (
    "iot-telemetry.service",
    "iot-servo.service",
    "iot-motors.service",
    "iot-display.service",
    "iot-bluetooth-controller.service",
)


def print_step(message: str) -> None:
    print(f"\n==> {message}", flush=True)


def print_info(message: str) -> None:
    print(f"    {message}", flush=True)


def find_project_root() -> Path:
    candidates: list[Path] = []

    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent)

    candidates.extend(
        [
            Path.cwd().resolve(),
            Path(__file__).resolve().parent,
            Path(__file__).resolve().parent.parent,
        ]
    )

    for base in list(candidates):
        candidates.extend(base.parents)

    seen: set[Path] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        if (candidate / "docker-compose.yml").is_file() and (candidate / "scripts").is_dir():
            return candidate

    raise RuntimeError(
        "Cannot find iot_mqtt_services project root. Put IoTLauncher.exe into the iot_mqtt_services folder."
    )


def config_path(project_root: Path) -> Path:
    exe_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else project_root
    local_config = exe_dir / "launcher_config.json"
    if local_config.exists():
        return local_config
    return project_root / "launcher_config.json"


def load_config(project_root: Path) -> tuple[dict[str, Any], Path]:
    path = config_path(project_root)

    if not path.exists():
        path.write_text(json.dumps(DEFAULT_CONFIG, indent=2), encoding="utf-8")
        print_info(f"Created default config: {path}")

    with path.open("r", encoding="utf-8") as file:
        user_config = json.load(file)

    config = {**DEFAULT_CONFIG, **user_config}
    return config, path


def run(command: list[str], cwd: Path | None = None, check: bool = True) -> int:
    print_info(" ".join(command))
    completed = subprocess.run(command, cwd=str(cwd) if cwd else None)
    if check and completed.returncode != 0:
        raise subprocess.CalledProcessError(completed.returncode, command)
    return completed.returncode


def masked(value: str) -> str:
    return "*" * min(len(value), 8) if value else ""


def pi_password(config: dict[str, Any]) -> str:
    return str(config.get("pi_password", "") or "")


def capture(command: list[str], timeout: int = 10) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout)


def command_exists(name: str) -> bool:
    return shutil.which(name) is not None


def docker_engine_ready() -> bool:
    try:
        completed = capture(["docker", "info"], timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


def docker_desktop_candidates() -> list[Path]:
    candidates: list[Path] = []
    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData"):
        base = os.environ.get(env_name)
        if base:
            candidates.append(Path(base) / "Docker" / "Docker" / "Docker Desktop.exe")
            candidates.append(Path(base) / "Docker" / "Docker Desktop.exe")
    return candidates


def wait_for_docker_engine(timeout_seconds: int) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if docker_engine_ready():
            return True
        time.sleep(3)
    return False


def start_docker_desktop(config: dict[str, Any]) -> None:
    if docker_engine_ready():
        print_info("Docker engine is already running.")
        return

    if not config.get("auto_start_docker_desktop", True):
        raise RuntimeError("Docker Desktop is not running. Start Docker Desktop and run launcher again.")

    docker_desktop = next((path for path in docker_desktop_candidates() if path.exists()), None)
    if not docker_desktop:
        raise RuntimeError("Docker Desktop is not running, and Docker Desktop.exe was not found.")

    print_info(f"Starting Docker Desktop: {docker_desktop}")
    subprocess.Popen(
        [str(docker_desktop)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        close_fds=True,
    )

    timeout_seconds = int(config.get("docker_start_timeout_seconds", 180))
    print_info(f"Waiting up to {timeout_seconds} seconds for Docker engine...")
    if not wait_for_docker_engine(timeout_seconds):
        raise RuntimeError("Docker Desktop started, but Docker engine did not become ready in time.")

    print_info("Docker engine is ready.")


def local_ip_for_network() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return socket.gethostbyname(socket.gethostname())
    finally:
        sock.close()


def resolve_pc_mqtt_host(config: dict[str, Any]) -> str:
    configured = str(config.get("pc_mqtt_host", "auto")).strip()
    if configured and configured.lower() != "auto":
        return configured
    return local_ip_for_network()


def can_connect(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def discover_ssh_hosts(local_ip: str, timeout: float = 0.35) -> list[str]:
    network = ipaddress.ip_network(f"{local_ip}/24", strict=False)
    hosts = [str(ip) for ip in network.hosts() if str(ip) != local_ip]
    found: list[str] = []

    def probe(host: str) -> str | None:
        return host if can_connect(host, 22, timeout=timeout) else None

    with ThreadPoolExecutor(max_workers=64) as pool:
        futures = [pool.submit(probe, host) for host in hosts]
        for future in as_completed(futures):
            host = future.result()
            if host:
                found.append(host)

    return sorted(found, key=lambda value: tuple(int(part) for part in value.split(".")))


def find_raspberry_pi_hosts_by_login(config: dict[str, Any], hosts: list[str]) -> list[str]:
    password = pi_password(config)
    if not password or paramiko is None or not hosts:
        return []

    user = str(config.get("pi_user", "pi"))
    device_id = str(config.get("device_id", "raspi-01")).lower()

    def probe(host: str) -> str | None:
        ssh_module = require_paramiko()
        client = ssh_module.SSHClient()
        client.set_missing_host_key_policy(ssh_module.AutoAddPolicy())
        try:
            client.connect(
                hostname=host,
                username=user,
                password=password,
                timeout=2.5,
                auth_timeout=2.5,
                banner_timeout=2.5,
                look_for_keys=False,
                allow_agent=False,
            )
            _, stdout, _ = client.exec_command(
                "hostname; cat /proc/device-tree/model 2>/dev/null || true",
                timeout=5,
            )
            output = stdout.read().decode("utf-8", errors="replace").lower()
            if "raspberry pi" in output or device_id in output or "raspberry" in output:
                return host
        except Exception:
            return None
        finally:
            client.close()
        return None

    found: list[str] = []
    with ThreadPoolExecutor(max_workers=min(16, max(1, len(hosts)))) as pool:
        futures = [pool.submit(probe, host) for host in hosts]
        for future in as_completed(futures):
            host = future.result()
            if host:
                found.append(host)

    return sorted(found, key=lambda value: tuple(int(part) for part in value.split(".")))


def choose_pi_host(config: dict[str, Any], pc_mqtt_host: str) -> str | None:
    configured = str(config.get("pi_host", "")).strip()
    candidates = [configured] if configured else []
    candidates.extend(["raspberrypi.local", "raspi.local", f"{config.get('device_id', 'raspi-01')}.local"])

    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        print_info(f"Checking Raspberry Pi SSH: {candidate}:22")
        if can_connect(candidate, 22, timeout=3.0):
            return candidate

    if not config.get("scan_subnet_for_ssh", True):
        return None

    print_info("Raspberry Pi hostname was not reachable. Scanning local /24 network for SSH...")
    hosts = discover_ssh_hosts(pc_mqtt_host)
    if len(hosts) == 1:
        print_info(f"Found one SSH host: {hosts[0]}")
        return hosts[0]

    if hosts:
        pi_hosts = find_raspberry_pi_hosts_by_login(config, hosts)
        if len(pi_hosts) == 1:
            print_info(f"Found Raspberry Pi by SSH login: {pi_hosts[0]}")
            return pi_hosts[0]
        if pi_hosts:
            print_info("Found several Raspberry Pi SSH hosts. Set pi_host in launcher_config.json:")
            for host in pi_hosts:
                print_info(f"- {host}")
            return None

        print_info("Found several SSH hosts. Set pi_host in launcher_config.json to avoid choosing the wrong one:")
        for host in hosts:
            print_info(f"- {host}")
    return None


def require_paramiko() -> Any:
    if paramiko is None:
        raise RuntimeError(
            "Password SSH mode requires paramiko. Rebuild IoTLauncher.exe with scripts/build_launcher_exe.ps1."
        )
    return paramiko


def ssh_exec_password(
    pi_user: str,
    pi_host: str,
    password: str,
    command: str,
    timeout_seconds: int = 180,
    sudo_password: bool = False,
) -> tuple[int, str, str]:
    ssh_module = require_paramiko()
    client = ssh_module.SSHClient()
    client.set_missing_host_key_policy(ssh_module.AutoAddPolicy())
    try:
        client.connect(
            hostname=pi_host,
            username=pi_user,
            password=password,
            timeout=10,
            auth_timeout=15,
            banner_timeout=15,
            look_for_keys=False,
            allow_agent=False,
        )
        stdin, stdout, stderr = client.exec_command(
            command,
            timeout=timeout_seconds,
            get_pty=sudo_password,
        )
        if sudo_password:
            stdin.write(password + "\n")
            stdin.flush()

        output = stdout.read().decode("utf-8", errors="replace")
        error = stderr.read().decode("utf-8", errors="replace")
        rc = stdout.channel.recv_exit_status()
        if output:
            print(output, end="" if output.endswith("\n") else "\n")
        if error:
            print(error, end="" if error.endswith("\n") else "\n", file=sys.stderr)
        return rc, output, error
    finally:
        client.close()


def sftp_mkdirs(sftp: Any, remote_path: str) -> None:
    current = ""
    for part in remote_path.strip("/").split("/"):
        current += "/" + part
        try:
            sftp.stat(current)
        except OSError:
            sftp.mkdir(current)


def should_archive_file(path: Path, project_root: Path) -> bool:
    relative = path.relative_to(project_root)
    blocked_parts = {".venv", ".venv-build", "__pycache__", "build"}
    if any(part in blocked_parts for part in relative.parts):
        return False
    if path.suffix in {".pyc", ".pyo"}:
        return False
    if relative.as_posix() in {"IoTLauncher.exe", "launcher_config.json"}:
        return False
    if relative.name.startswith(".tmp_"):
        return False
    return True


def create_project_archive(project_root: Path) -> Path:
    handle = tempfile.NamedTemporaryFile(prefix="iot_mqtt_services_", suffix=".tar.gz", delete=False)
    archive_path = Path(handle.name)
    handle.close()

    with tarfile.open(archive_path, "w:gz") as archive:
        for path in project_root.rglob("*"):
            if path.is_file() and should_archive_file(path, project_root):
                archive.add(path, arcname=path.relative_to(project_root).as_posix())

    return archive_path


def start_pc_stack(project_root: Path, config: dict[str, Any]) -> None:
    print_step("Starting local MQTT broker and API")

    if not command_exists("docker"):
        raise RuntimeError("Docker was not found. Install Docker Desktop or start MQTT/API manually.")

    start_docker_desktop(config)
    run(["docker", "compose", "up", "-d", "--build"], cwd=project_root)


def wait_for_api(api_url: str, timeout_seconds: int = 90) -> bool:
    parsed = urllib.parse.urlsplit(api_url)
    health_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "/health", "", ""))

    print_step(f"Waiting for API: {health_url}")
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=3) as response:
                if 200 <= response.status < 300:
                    print_info("API is ready.")
                    return True
        except Exception:
            time.sleep(2)

    print_info("API did not answer in time. Browser will still open.")
    return False


def remote_installed(pi_user: str, pi_host: str) -> bool:
    command = [
        "ssh",
        "-o",
        "ConnectTimeout=6",
        f"{pi_user}@{pi_host}",
        "test -x /opt/iot_mqtt_services/raspberry_pi/.venv/bin/python && "
        "systemctl list-unit-files iot-servo.service >/dev/null 2>&1 && "
        "systemctl list-unit-files iot-display.service >/dev/null 2>&1",
    ]
    return run(command, check=False) == 0


def remote_installed_password(pi_user: str, pi_host: str, password: str) -> bool:
    command = (
        "test -x /opt/iot_mqtt_services/raspberry_pi/.venv/bin/python && "
        "systemctl list-unit-files iot-servo.service >/dev/null 2>&1 && "
        "systemctl list-unit-files iot-display.service >/dev/null 2>&1"
    )
    rc, _, _ = ssh_exec_password(pi_user, pi_host, password, command, timeout_seconds=30)
    return rc == 0


def restart_remote_services(pi_user: str, pi_host: str) -> None:
    print_step("Starting Raspberry Pi services")
    joined_services = " ".join(SERVICE_NAMES)
    remote_command = (
        f"sudo systemctl restart {joined_services} && "
        f"systemctl --no-pager --full status {joined_services} || true"
    )
    run(["ssh", "-o", "ConnectTimeout=8", f"{pi_user}@{pi_host}", remote_command], check=False)


def restart_remote_services_password(pi_user: str, pi_host: str, password: str) -> None:
    print_step("Starting Raspberry Pi services")
    joined_services = " ".join(SERVICE_NAMES)
    remote_command = (
        f"systemctl restart {joined_services} && "
        f"systemctl --no-pager --full status {joined_services} || true"
    )
    sudo_command = "sudo -S -p '' bash -lc " + shlex.quote(remote_command)
    ssh_exec_password(pi_user, pi_host, password, sudo_command, timeout_seconds=180, sudo_password=True)


def verify_remote_services(pi_user: str, pi_host: str) -> None:
    print_step("Verifying Raspberry Pi services")
    joined_services = " ".join(SERVICE_NAMES)
    remote_command = (
        "set +e; "
        f"for service in {joined_services}; do "
        "printf '%s: ' \"$service\"; "
        "systemctl is-active \"$service\"; "
        "done; "
        "echo ''; "
        "echo 'Last display logs:'; "
        "journalctl -u iot-display.service -n 25 --no-pager"
    )
    run(["ssh", "-o", "ConnectTimeout=8", f"{pi_user}@{pi_host}", remote_command], check=False)


def verify_remote_services_password(pi_user: str, pi_host: str, password: str) -> None:
    print_step("Verifying Raspberry Pi services")
    joined_services = " ".join(SERVICE_NAMES)
    remote_command = (
        "set +e; "
        f"for service in {joined_services}; do "
        "printf '%s: ' \"$service\"; "
        "systemctl is-active \"$service\"; "
        "done; "
        "echo ''; "
        "echo 'Last display logs:'; "
        "journalctl -u iot-display.service -n 25 --no-pager"
    )
    sudo_command = "sudo -S -p '' bash -lc " + shlex.quote(remote_command)
    ssh_exec_password(pi_user, pi_host, password, sudo_command, timeout_seconds=120, sudo_password=True)


def deploy_to_pi(
    project_root: Path,
    config: dict[str, Any],
    pi_host: str,
    pc_mqtt_host: str,
    skip_apt: bool = False,
    skip_interfaces: bool = False,
) -> None:
    print_step("Installing/updating Raspberry Pi services")

    script = project_root / "scripts" / "deploy_to_pi.ps1"
    if not script.exists():
        raise RuntimeError(f"Deploy script was not found: {script}")

    command = [
        "powershell",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-PiHost",
        pi_host,
        "-PiUser",
        str(config["pi_user"]),
        "-PcMqttHost",
        pc_mqtt_host,
        "-DeviceId",
        str(config["device_id"]),
        "-MqttPort",
        str(config["mqtt_port"]),
    ]
    if skip_apt:
        command.append("-SkipApt")
    if skip_interfaces:
        command.append("-SkipInterfaces")
    run(command, cwd=project_root)


def deploy_to_pi_password(
    project_root: Path,
    config: dict[str, Any],
    pi_host: str,
    pc_mqtt_host: str,
    password: str,
    skip_apt: bool = False,
    skip_interfaces: bool = False,
) -> None:
    print_step("Installing/updating Raspberry Pi services")
    print_info(f"Using password SSH for {config['pi_user']}@{pi_host}: {masked(password)}")

    ssh_module = require_paramiko()
    archive_path = create_project_archive(project_root)
    remote_tmp = "/tmp/iot_mqtt_services_deploy"
    remote_archive = f"{remote_tmp}/project.tar.gz"

    try:
        ssh_exec_password(
            str(config["pi_user"]),
            pi_host,
            password,
            f"rm -rf {shlex.quote(remote_tmp)} && mkdir -p {shlex.quote(remote_tmp)}",
            timeout_seconds=30,
        )

        client = ssh_module.SSHClient()
        client.set_missing_host_key_policy(ssh_module.AutoAddPolicy())
        try:
            client.connect(
                hostname=pi_host,
                username=str(config["pi_user"]),
                password=password,
                timeout=10,
                auth_timeout=15,
                banner_timeout=15,
                look_for_keys=False,
                allow_agent=False,
            )
            with client.open_sftp() as sftp:
                sftp_mkdirs(sftp, remote_tmp)
                print_info("Uploading project archive to Raspberry Pi...")
                sftp.put(str(archive_path), remote_archive)
        finally:
            client.close()

        setup_args = [
            "--mqtt-host",
            shlex.quote(pc_mqtt_host),
            "--mqtt-port",
            shlex.quote(str(config["mqtt_port"])),
            "--device-id",
            shlex.quote(str(config["device_id"])),
            "--project-dir",
            "/opt/iot_mqtt_services",
            "--user",
            shlex.quote(str(config["pi_user"])),
        ]
        if skip_apt:
            setup_args.append("--skip-apt")
        if skip_interfaces:
            setup_args.append("--skip-interfaces")

        remote_command = (
            f"cd {shlex.quote(remote_tmp)} && "
            "tar -xzf project.tar.gz && "
            "sudo -S -p '' bash scripts/setup_raspberry_pi.sh "
            + " ".join(setup_args)
        )
        rc, _, _ = ssh_exec_password(
            str(config["pi_user"]),
            pi_host,
            password,
            remote_command,
            timeout_seconds=900,
            sudo_password=True,
        )
        if rc != 0:
            raise RuntimeError(f"Raspberry Pi setup failed with exit code {rc}.")
    finally:
        archive_path.unlink(missing_ok=True)


def handle_pi(project_root: Path, config: dict[str, Any], pc_mqtt_host: str) -> None:
    print_step("Checking Raspberry Pi")

    pi_host = choose_pi_host(config, pc_mqtt_host)
    if not pi_host:
        print_info("Raspberry Pi was not found. PC server will keep running.")
        return

    pi_user = str(config["pi_user"])
    password = pi_password(config)
    print_info(f"Using Raspberry Pi: {pi_user}@{pi_host}")

    if password:
        installed = remote_installed_password(pi_user, pi_host, password)
    else:
        installed = remote_installed(pi_user, pi_host)

    if installed and config.get("sync_pi_on_start", True):
        if password:
            deploy_to_pi_password(
                project_root,
                config,
                pi_host,
                pc_mqtt_host,
                password,
                skip_apt=bool(config.get("skip_pi_apt_on_sync", True)),
                skip_interfaces=bool(config.get("skip_pi_interfaces_on_sync", True)),
            )
            verify_remote_services_password(pi_user, pi_host, password)
        else:
            deploy_to_pi(
                project_root,
                config,
                pi_host,
                pc_mqtt_host,
                skip_apt=bool(config.get("skip_pi_apt_on_sync", True)),
                skip_interfaces=bool(config.get("skip_pi_interfaces_on_sync", True)),
            )
            verify_remote_services(pi_user, pi_host)
        return

    if installed:
        if config.get("restart_pi_services", True):
            if password:
                restart_remote_services_password(pi_user, pi_host, password)
                verify_remote_services_password(pi_user, pi_host, password)
            else:
                restart_remote_services(pi_user, pi_host)
                verify_remote_services(pi_user, pi_host)
        return

    if config.get("setup_pi_if_missing", True):
        if password:
            deploy_to_pi_password(project_root, config, pi_host, pc_mqtt_host, password)
            verify_remote_services_password(pi_user, pi_host, password)
        else:
            deploy_to_pi(project_root, config, pi_host, pc_mqtt_host)
            verify_remote_services(pi_user, pi_host)
    else:
        print_info("Raspberry Pi services are not installed and setup_pi_if_missing is false.")


def handle_pico(project_root: Path, config: dict[str, Any], pc_mqtt_host: str) -> None:
    if not config.get("pico_enabled", True):
        return
    if not config.get("pico_auto_deploy", False):
        print_info("Skipping Pico deploy because pico_auto_deploy is false.")
        return

    firmware_mode = str(config.get("pico_firmware_mode", "micropython")).strip().lower()
    bluetooth_target = str(config.get("bluetooth_controller_target", "")).strip().lower()
    if bluetooth_target == "pico" and firmware_mode in {"auto", "micropython"}:
        firmware_mode = "bluetooth"

    if firmware_mode in {"bluetooth", "wireless", "bt"}:
        script = project_root / "scripts" / "build_pico_w2_bluetooth.ps1"
        if not script.exists():
            print_info(f"Skipping Pico Bluetooth deploy because script was not found: {script}")
            return

        print_step("Building/flashing Raspberry Pi Pico W2 Bluetooth controller firmware")
        command = [
            "powershell",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            "-ComPort",
            str(config.get("pico_com_port", "auto")),
            "-WifiSsid",
            str(config.get("pico_wifi_ssid", "auto") or "auto"),
            "-WifiPassword",
            str(config.get("pico_wifi_password", "auto") or "auto"),
            "-MqttHost",
            pc_mqtt_host,
            "-MqttPort",
            str(config.get("mqtt_port", 1883)),
            "-DeviceId",
            str(config.get("pico_device_id", "pico-joystick-01")),
            "-TopicPrefix",
            str(config.get("pico_topic_prefix", "iot")),
            "-ControllerAddress",
            str(config.get("bluetooth_controller_address", "auto")),
            "-ControllerName",
            str(config.get("bluetooth_controller_name", "Wireless Controller")),
        ]
        if not config.get("pico_flash_on_start", True):
            command.append("-NoFlash")
        if config.get("pico_install_build_dependencies", False):
            command.append("-InstallDependencies")

        try:
            run(command, cwd=project_root)
        except Exception as exc:
            print_info(f"Pico Bluetooth deploy failed, continuing with PC/Raspberry Pi services: {exc}")
        return

    script = project_root / "scripts" / "upload_to_pico_w2.ps1"
    if not script.exists():
        print_info(f"Skipping Pico deploy because script was not found: {script}")
        return

    print_step("Uploading Raspberry Pi Pico W2 joystick app")
    command = [
        "powershell",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-ComPort",
        str(config.get("pico_com_port", "auto")),
        "-WifiSsid",
        str(config.get("pico_wifi_ssid", "auto") or "auto"),
        "-WifiPassword",
        str(config.get("pico_wifi_password", "auto") or "auto"),
        "-MqttHost",
        pc_mqtt_host,
        "-MqttPort",
        str(config.get("mqtt_port", 1883)),
        "-DeviceId",
        str(config.get("pico_device_id", "pico-joystick-01")),
        "-TopicPrefix",
        str(config.get("pico_topic_prefix", "iot")),
        "-JoystickXAdc",
        str(config.get("pico_joystick_x_adc", 26)),
        "-JoystickYAdc",
        str(config.get("pico_joystick_y_adc", 27)),
        "-JoystickButtonPin",
        str(config.get("pico_joystick_button_pin", 15)),
    ]

    try:
        run(command, cwd=project_root)
    except Exception as exc:
        print_info(f"Pico deploy failed, continuing with PC/Raspberry Pi services: {exc}")


def handle_bluetooth_controller(project_root: Path, config: dict[str, Any]) -> None:
    if not config.get("bluetooth_controller_enabled", True):
        return
    target_mode = str(config.get("bluetooth_controller_target", "raspberry_pi")).strip().lower()
    if target_mode == "pico":
        if not config.get("bluetooth_controller_auto_handoff", True):
            print_info("Skipping Bluetooth controller release because bluetooth_controller_auto_handoff is false.")
            return
        script = project_root / "scripts" / "release_bluetooth_controller.ps1"
        if not script.exists():
            print_info(f"Skipping Bluetooth controller release because script was not found: {script}")
            return
        print_step("Releasing Bluetooth controller from Windows for Pico")
        command = [
            "powershell",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            "-ControllerAddress",
            str(config.get("bluetooth_controller_address", "auto")),
            "-ControllerName",
            str(config.get("bluetooth_controller_name", "Wireless Controller")),
            "-ReEnableAfterSeconds",
            str(config.get("bluetooth_controller_reenable_after_seconds", 45)),
        ]
        try:
            run(command, cwd=project_root)
        except Exception as exc:
            print_info(f"Bluetooth controller release failed, continuing: {exc}")
        return
    if target_mode not in {"raspberry_pi", "raspi", "pi"}:
        print_info(f"Skipping Bluetooth controller handoff because target is unknown: {target_mode}")
        return
    if not config.get("bluetooth_controller_auto_handoff", True):
        print_info("Skipping Bluetooth controller handoff because bluetooth_controller_auto_handoff is false.")
        return

    script = project_root / "scripts" / "handoff_bluetooth_controller.ps1"
    if not script.exists():
        print_info(f"Skipping Bluetooth controller handoff because script was not found: {script}")
        return

    print_step("Handing Bluetooth controller to Raspberry Pi")
    command = [
        "powershell",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-ControllerAddress",
        str(config.get("bluetooth_controller_address", "auto")),
        "-ControllerName",
        str(config.get("bluetooth_controller_name", "Wireless Controller")),
        "-TargetDevice",
        str(config.get("device_id", "raspi-01")),
        "-ApiUrl",
        str(config.get("api_url", "http://localhost:8000/")),
        "-ReEnableAfterSeconds",
        str(config.get("bluetooth_controller_reenable_after_seconds", 45)),
    ]
    if config.get("bluetooth_controller_pair_on_handoff", False):
        command.append("-Pair")

    try:
        run(command, cwd=project_root)
    except Exception as exc:
        print_info(f"Bluetooth controller handoff failed, continuing: {exc}")


def open_browser(api_url: str) -> None:
    print_step(f"Opening browser: {api_url}")
    webbrowser.open(api_url, new=2)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Start local MQTT IoT stack and Raspberry Pi services.")
    parser.add_argument("--no-pause", action="store_true", help="Do not wait for Enter before closing.")
    parser.add_argument("--config", type=Path, help="Use a custom launcher_config.json path.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    try:
        project_root = find_project_root()
        config, path = load_config(project_root)
        if args.config:
            with args.config.open("r", encoding="utf-8") as file:
                config = {**config, **json.load(file)}
            path = args.config

        print_step("IoT launcher")
        print_info(f"Project: {project_root}")
        print_info(f"Config:  {path}")

        pc_mqtt_host = resolve_pc_mqtt_host(config)
        print_info(f"PC MQTT host for devices: {pc_mqtt_host}")

        if config.get("start_pc_docker", True):
            start_pc_stack(project_root, config)
        else:
            print_info("Skipping Docker Compose because start_pc_docker is false.")

        wait_for_api(str(config["api_url"]))
        handle_pi(project_root, config, pc_mqtt_host)
        handle_bluetooth_controller(project_root, config)
        handle_pico(project_root, config, pc_mqtt_host)

        if config.get("open_browser", True):
            open_browser(str(config["api_url"]))

        print_step("Ready")
        print_info("Local API is running. You can close this window; Docker/systemd services keep running.")
        return 0
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        keep_open = True
        try:
            project_root = find_project_root()
            config, _ = load_config(project_root)
            keep_open = bool(config.get("keep_console_open", True))
        except Exception:
            pass

        if keep_open and not args.no_pause:
            try:
                input("\nPress Enter to close this window...")
            except EOFError:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
