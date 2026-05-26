param(
    [Parameter(Mandatory = $true)]
    [string]$PiHost,

    [string]$PiUser = "pi",

    [Parameter(Mandatory = $true)]
    [string]$PcMqttHost,

    [string]$DeviceId = "raspi-01",
    [string]$MqttPort = "1883",
    [string]$RemoteTmp = "/tmp/iot_mqtt_services_deploy",
    [string]$ProjectDir = "/opt/iot_mqtt_services",
    [switch]$StartPcDocker,
    [switch]$SkipApt,
    [switch]$SkipInterfaces,
    [switch]$NoStart
)

$ErrorActionPreference = "Stop"

function Quote-Bash {
    param([string]$Value)
    return "'" + ($Value -replace "'", "'\''") + "'"
}

function Require-Command {
    param([string]$Name)

    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "Command '$Name' was not found. Install or enable it, then run this script again."
    }
}

Require-Command ssh
Require-Command scp
Require-Command tar

$root = Split-Path -Parent $PSScriptRoot
$target = "$PiUser@$PiHost"
$archive = Join-Path $env:TEMP ("iot_mqtt_services_{0}.tar.gz" -f ([DateTimeOffset]::Now.ToUnixTimeSeconds()))

try {
    if ($StartPcDocker) {
        Write-Host "Starting PC MQTT broker and API with Docker Compose..."
        docker compose --project-directory $root up -d --build
    }

    Write-Host "Packing project from $root..."
    tar `
        --exclude ".venv" `
        --exclude "__pycache__" `
        --exclude "*.pyc" `
        -czf $archive `
        -C $root .

    Write-Host "Preparing remote directory $RemoteTmp on $target..."
    ssh $target "rm -rf $(Quote-Bash $RemoteTmp) && mkdir -p $(Quote-Bash $RemoteTmp)"

    Write-Host "Uploading project archive to Raspberry Pi..."
    scp $archive "${target}:$RemoteTmp/project.tar.gz"

    Write-Host "Unpacking and running Raspberry Pi setup..."

    $setupArgs = @(
        "--mqtt-host", (Quote-Bash $PcMqttHost),
        "--mqtt-port", (Quote-Bash $MqttPort),
        "--device-id", (Quote-Bash $DeviceId),
        "--project-dir", (Quote-Bash $ProjectDir),
        "--user", (Quote-Bash $PiUser)
    )

    if ($SkipApt) {
        $setupArgs += "--skip-apt"
    }
    if ($SkipInterfaces) {
        $setupArgs += "--skip-interfaces"
    }
    if ($NoStart) {
        $setupArgs += "--no-start"
    }

    $remoteCommand = @"
set -e
cd $(Quote-Bash $RemoteTmp)
tar -xzf project.tar.gz
sudo bash scripts/setup_raspberry_pi.sh $($setupArgs -join ' ')
"@

    ssh $target $remoteCommand

    Write-Host ""
    Write-Host "Done."
    Write-Host "PC API: http://localhost:8000/docs"
    Write-Host "Raspberry Pi logs:"
    Write-Host "  ssh $target `"journalctl -u iot-telemetry -f`""
    Write-Host "  ssh $target `"journalctl -u iot-servo -f`""
    Write-Host "  ssh $target `"journalctl -u iot-motors -f`""
    Write-Host "  ssh $target `"journalctl -u iot-display -f`""
}
finally {
    if (Test-Path $archive) {
        Remove-Item -LiteralPath $archive -Force
    }
}
