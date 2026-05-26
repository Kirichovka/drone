param(
    [string]$ControllerAddress = "auto",
    [string]$ControllerName = "Wireless Controller",
    [string]$TargetDevice = "raspi-01",
    [string]$ApiUrl = "http://localhost:8000",
    [int]$ConnectDelayMs = 3500,
    [int]$ReEnableAfterSeconds = 45,
    [switch]$Pair,
    [switch]$NoDisconnect
)

$ErrorActionPreference = "Stop"

function Test-IsAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function ConvertTo-ShellArgument {
    param([string]$Value)
    if ($Value -notmatch '[\s"]') {
        return $Value
    }
    return '"' + ($Value.Replace('\', '\\').Replace('"', '\"')) + '"'
}

if (!$NoDisconnect -and !(Test-IsAdministrator)) {
    $arguments = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $PSCommandPath)
    foreach ($key in $PSBoundParameters.Keys) {
        $value = $PSBoundParameters[$key]
        if ($value -is [System.Management.Automation.SwitchParameter]) {
            if ($value.IsPresent) {
                $arguments += "-$key"
            }
        }
        else {
            $arguments += "-$key"
            $arguments += [string]$value
        }
    }

    Write-Host "Requesting Administrator rights to disconnect the controller from Windows..."
    $process = Start-Process powershell -Verb RunAs -Wait -PassThru -ArgumentList (($arguments | ForEach-Object { ConvertTo-ShellArgument $_ }) -join " ")
    exit $process.ExitCode
}

function ConvertTo-BluetoothAddress {
    param([string]$Value)
    $clean = ($Value -replace "[:\-\s]", "").ToUpperInvariant()
    if ($clean.Length -ne 12) {
        throw "Invalid Bluetooth address: $Value"
    }
    return (($clean -split "(.{2})" | Where-Object { $_ }) -join ":")
}

function Get-ControllerCandidate {
    $devices = Get-PnpDevice -PresentOnly |
        Where-Object {
            $_.FriendlyName -match [regex]::Escape($ControllerName) -and
            $_.InstanceId -match "BTHENUM\\DEV_([0-9A-Fa-f]{12})"
        } |
        Sort-Object Class, FriendlyName

    if (!$devices) {
        throw "Bluetooth controller '$ControllerName' was not found on this PC."
    }

    $device = $devices | Select-Object -First 1
    $rawAddress = [regex]::Match($device.InstanceId, "DEV_([0-9A-Fa-f]{12})").Groups[1].Value
    $address = ConvertTo-BluetoothAddress $rawAddress
    $related = Get-PnpDevice -PresentOnly |
        Where-Object { $_.InstanceId -match $rawAddress -or $_.InstanceId -match ($rawAddress.ToUpperInvariant()) }

    return [PSCustomObject]@{
        Name = $device.FriendlyName
        Address = $address
        RawAddress = $rawAddress.ToUpperInvariant()
        BluetoothInstanceId = $device.InstanceId
        RelatedInstanceIds = @($related | Select-Object -ExpandProperty InstanceId)
    }
}

function Save-ControllerMemory {
    param([object]$Controller)
    $root = Split-Path -Parent $PSScriptRoot
    $path = Join-Path $root "bluetooth_controller.json"
    $Controller | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $path -Encoding UTF8
    Write-Host "Remembered controller: $path"
}

function Send-HandoffCommand {
    param([object]$Controller)
    $payload = @{
        target = "bluetooth"
        payload = @{
            action = "remember_and_connect"
            address = $Controller.Address
            name = $Controller.Name
            connect_delay_ms = $ConnectDelayMs
            pair = [bool]$Pair
        }
    } | ConvertTo-Json -Depth 8

    $uri = "$($ApiUrl.TrimEnd('/'))/devices/$TargetDevice/raw-command"
    Write-Host "Sending Bluetooth handoff to ${TargetDevice}: $($Controller.Name) $($Controller.Address)"
    Invoke-RestMethod -Uri $uri -Method Post -ContentType "application/json" -Body $payload | ConvertTo-Json -Depth 8
}

function Set-ControllerEnabled {
    param(
        [object]$Controller,
        [bool]$Enabled
    )

    $ids = @($Controller.RelatedInstanceIds) |
        Where-Object { $_ -match $Controller.RawAddress -or $_ -match "VID&0002054C_PID&09CC" } |
        Select-Object -Unique

    if (!$ids) {
        $ids = @($Controller.BluetoothInstanceId)
    }

    foreach ($id in $ids) {
        try {
            if ($Enabled) {
                Write-Host "Re-enabling PC device: $id"
                Enable-PnpDevice -InstanceId $id -Confirm:$false -ErrorAction Stop
            }
            else {
                Write-Host "Disabling PC device: $id"
                Disable-PnpDevice -InstanceId $id -Confirm:$false -ErrorAction Stop
            }
        }
        catch {
            Write-Host "Cannot change PC device state. Run PowerShell as Administrator if Windows keeps the controller connected."
            Write-Host $_.Exception.Message
        }
    }
}

if ($ControllerAddress -eq "auto") {
    $controller = Get-ControllerCandidate
}
else {
    $controller = [PSCustomObject]@{
        Name = $ControllerName
        Address = ConvertTo-BluetoothAddress $ControllerAddress
        RawAddress = (($ControllerAddress -replace "[:\-\s]", "").ToUpperInvariant())
        BluetoothInstanceId = ""
        RelatedInstanceIds = @()
    }
}

Save-ControllerMemory $controller
Send-HandoffCommand $controller

if (!$NoDisconnect) {
    Set-ControllerEnabled -Controller $controller -Enabled $false
    if ($ReEnableAfterSeconds -gt 0) {
        Write-Host "Waiting $ReEnableAfterSeconds seconds before re-enabling PC-side device entries..."
        Start-Sleep -Seconds $ReEnableAfterSeconds
        Set-ControllerEnabled -Controller $controller -Enabled $true
    }
}
