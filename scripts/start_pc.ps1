$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$serverDir = Join-Path $root "pc_server"
$venvDir = Join-Path $root ".venv"

if (!(Test-Path $venvDir)) {
    python -m venv $venvDir
}

& (Join-Path $venvDir "Scripts\python.exe") -m pip install -r (Join-Path $serverDir "requirements.txt")

if (!$env:MQTT_HOST) {
    $env:MQTT_HOST = "localhost"
}
if (!$env:MQTT_PORT) {
    $env:MQTT_PORT = "1883"
}

& (Join-Path $venvDir "Scripts\python.exe") -m uvicorn app.main:app --app-dir $serverDir --host 0.0.0.0 --port 8000

