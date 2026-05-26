$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$buildVenv = Join-Path $root "launcher\.venv-build"
$launcher = Join-Path $root "launcher\iot_launcher.py"
$workPath = Join-Path $root "launcher\build"
$specPath = Join-Path $root "launcher"
$exePath = Join-Path $root "IoTLauncher.exe"
$configPath = Join-Path $root "launcher_config.json"
$exampleConfig = Join-Path $root "launcher\launcher_config.example.json"

function Invoke-Native {
    param(
        [Parameter(Mandatory = $true)]
        [string]$FilePath,

        [Parameter(ValueFromRemainingArguments = $true)]
        [string[]]$Arguments
    )

    & $FilePath @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed with exit code ${LASTEXITCODE}: $FilePath $($Arguments -join ' ')"
    }
}

if (!(Test-Path $launcher)) {
    throw "Launcher script was not found: $launcher"
}

if (!(Test-Path $buildVenv)) {
    python -m venv $buildVenv
}

$python = Join-Path $buildVenv "Scripts\python.exe"
Invoke-Native $python -m pip install --upgrade pip
Invoke-Native $python -m pip install pyinstaller paramiko

if (!(Test-Path $configPath)) {
    Copy-Item -LiteralPath $exampleConfig -Destination $configPath
    Write-Host "Created launcher config: $configPath"
}

$runningLaunchers = Get-Process -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -eq $exePath }

if ($runningLaunchers) {
    Write-Host "Stopping running IoTLauncher.exe before rebuild..."
    $runningLaunchers | Stop-Process -Force
    Start-Sleep -Seconds 1
}

Invoke-Native $python -m PyInstaller `
    --onefile `
    --console `
    --name IoTLauncher `
    --distpath $root `
    --workpath $workPath `
    --specpath $specPath `
    $launcher

if (!(Test-Path $exePath)) {
    throw "Build finished, but exe was not found: $exePath"
}

Write-Host ""
Write-Host "Built: $exePath"
Write-Host "Edit this file once if needed: $configPath"
Write-Host "Then double-click IoTLauncher.exe."
