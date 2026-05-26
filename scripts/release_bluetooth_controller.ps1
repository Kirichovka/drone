param(
    [string]$ControllerAddress = "auto",
    [string]$ControllerName = "Wireless Controller",
    [int]$ReEnableAfterSeconds = 45,
    [switch]$EnableOnly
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

function ConvertTo-BluetoothAddress {
    param([string]$Value)
    $clean = ($Value -replace "[:\-\s]", "").ToUpperInvariant()
    if ($clean.Length -ne 12) {
        throw "Invalid Bluetooth address: $Value"
    }
    return (($clean -split "(.{2})" | Where-Object { $_ }) -join ":")
}

function Get-MemoryPath {
    $root = Split-Path -Parent $PSScriptRoot
    return Join-Path $root "bluetooth_controller.json"
}

function Get-ControllerCandidate {
    if ($ControllerAddress -ne "auto") {
        $address = ConvertTo-BluetoothAddress $ControllerAddress
        $rawAddress = ($address -replace ":", "")
    }
    else {
        $memoryPath = Get-MemoryPath
        if (Test-Path $memoryPath) {
            $memory = Get-Content -LiteralPath $memoryPath -Raw | ConvertFrom-Json
            if ($memory.Address) {
                $address = ConvertTo-BluetoothAddress $memory.Address
                $rawAddress = ($address -replace ":", "")
            }
        }
    }

    if (!$rawAddress) {
        $device = Get-PnpDevice -PresentOnly |
            Where-Object {
                $_.FriendlyName -match [regex]::Escape($ControllerName) -and
                $_.InstanceId -match "BTHENUM\\DEV_([0-9A-Fa-f]{12})"
            } |
            Select-Object -First 1

        if (!$device) {
            throw "Bluetooth controller '$ControllerName' was not found on this PC."
        }
        $rawAddress = [regex]::Match($device.InstanceId, "DEV_([0-9A-Fa-f]{12})").Groups[1].Value.ToUpperInvariant()
        $address = ConvertTo-BluetoothAddress $rawAddress
    }

    $related = Get-PnpDevice |
        Where-Object { $_.InstanceId -match $rawAddress -or $_.InstanceId -match "VID&0002054C_PID&09CC" }

    return [PSCustomObject]@{
        Name = $ControllerName
        Address = $address
        RawAddress = $rawAddress.ToUpperInvariant()
        RelatedInstanceIds = @($related | Select-Object -ExpandProperty InstanceId)
    }
}

function Save-ControllerMemory {
    param([object]$Controller)
    $path = Get-MemoryPath
    $Controller | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $path -Encoding UTF8
}

function Set-ControllerEnabled {
    param(
        [object]$Controller,
        [bool]$Enabled
    )

    $ids = @($Controller.RelatedInstanceIds) |
        Where-Object { $_ -match $Controller.RawAddress -or $_ -match "VID&0002054C_PID&09CC" } |
        Select-Object -Unique

    foreach ($id in $ids) {
        try {
            if ($Enabled) {
                Write-Host "Re-enabling PC controller device: $id"
                Enable-PnpDevice -InstanceId $id -Confirm:$false -ErrorAction Stop
            }
            else {
                Write-Host "Disabling PC controller device: $id"
                Disable-PnpDevice -InstanceId $id -Confirm:$false -ErrorAction Stop
            }
        }
        catch {
            Write-Host "Cannot change device state: $id"
            Write-Host $_.Exception.Message
        }
    }
}

function Start-ReEnableHelper {
    param([object]$Controller)
    if ($ReEnableAfterSeconds -le 0) {
        return
    }

    $arguments = @(
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        $PSCommandPath,
        "-ControllerAddress",
        $Controller.Address,
        "-ControllerName",
        $Controller.Name,
        "-ReEnableAfterSeconds",
        "0",
        "-EnableOnly"
    )

    $script = "Start-Sleep -Seconds $ReEnableAfterSeconds; powershell " + (($arguments | ForEach-Object { ConvertTo-ShellArgument $_ }) -join " ")
    Start-Process powershell -WindowStyle Hidden -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", $script)
}

if (!(Test-IsAdministrator)) {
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

    Write-Host "Requesting Administrator rights to release the Bluetooth controller from Windows..."
    $process = Start-Process powershell -Verb RunAs -Wait -PassThru -ArgumentList (($arguments | ForEach-Object { ConvertTo-ShellArgument $_ }) -join " ")
    exit $process.ExitCode
}

$controller = Get-ControllerCandidate
Save-ControllerMemory $controller

if ($EnableOnly) {
    Set-ControllerEnabled -Controller $controller -Enabled $true
    exit 0
}

Set-ControllerEnabled -Controller $controller -Enabled $false
Start-ReEnableHelper -Controller $controller
Write-Host "Controller released for Pico: $($controller.Name) $($controller.Address)"
