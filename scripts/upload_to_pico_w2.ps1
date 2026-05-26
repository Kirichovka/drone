param(
    [string]$ComPort = "auto",
    [string]$WifiSsid = "auto",
    [string]$WifiPassword = "auto",
    [string]$MqttHost = "auto",
    [int]$MqttPort = 1883,
    [string]$DeviceId = "pico-joystick-01",
    [string]$TopicPrefix = "iot",
    [int]$JoystickXAdc = 26,
    [int]$JoystickYAdc = 27,
    [int]$JoystickButtonPin = 15,
    [int]$MpremoteTimeoutSeconds = 8,
    [switch]$NoAutoCenter,
    [switch]$InvertX,
    [switch]$NoInvertY
)

$ErrorActionPreference = "Stop"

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

function Get-PicoPort {
    $ports = Get-CimInstance Win32_SerialPort |
        Where-Object { $_.PNPDeviceID -match "VID_2E8A" } |
        Sort-Object DeviceID

    if (!$ports) {
        throw "Raspberry Pi Pico was not found as a serial device. Plug it in and try again."
    }

    return $ports[0].DeviceID
}

function Get-ConnectedWifiProfile {
    $interfaces = netsh wlan show interfaces
    $connectedBlocks = @()
    $current = @()

    foreach ($line in $interfaces) {
        if ($line -match "^\s*Name\s*:") {
            if ($current.Count -gt 0) {
                $connectedBlocks += ,$current
            }
            $current = @($line)
        }
        elseif ($current.Count -gt 0) {
            $current += $line
        }
    }
    if ($current.Count -gt 0) {
        $connectedBlocks += ,$current
    }

    foreach ($block in $connectedBlocks) {
        $text = $block -join "`n"
        if ($text -notmatch "(?im)^\s*State\s*:\s*connected\s*$") {
            continue
        }

        $alias = $null
        $ssid = $null
        $profile = $null

        foreach ($line in $block) {
            if ($line -match "^\s*Name\s*:\s*(.+?)\s*$") {
                $alias = $Matches[1]
            }
            elseif ($line -match "^\s*SSID\s*:\s*(.+?)\s*$") {
                $ssid = $Matches[1]
            }
            elseif ($line -match "^\s*Profile\s*:\s*(.+?)\s*$") {
                $profile = $Matches[1]
            }
        }

        if ($profile -or $ssid) {
            return [PSCustomObject]@{
                InterfaceAlias = $alias
                Ssid = if ($ssid) { $ssid } else { $profile }
                Profile = if ($profile) { $profile } else { $ssid }
            }
        }
    }

    $profile = Get-NetConnectionProfile |
        Where-Object { $_.InterfaceAlias -match "Wi-?Fi|Wireless|WLAN" -and $_.IPv4Connectivity -ne "Disconnected" } |
        Select-Object -First 1

    if ($profile) {
        return [PSCustomObject]@{
            InterfaceAlias = $profile.InterfaceAlias
            Ssid = $profile.Name
            Profile = $profile.Name
        }
    }

    throw "No connected Wi-Fi profile was found on this PC."
}

function Get-WifiProfilePassword {
    param([string]$ProfileName)

    $details = netsh wlan show profile name="$ProfileName" key=clear
    foreach ($line in $details) {
        if ($line -match "^\s*Key Content\s*:\s*(.*)$") {
            return $Matches[1].Trim()
        }
    }

    $authLine = $details | Where-Object { $_ -match "^\s*Authentication\s*:" } | Select-Object -First 1
    if ($authLine -and $authLine -match "Open") {
        return ""
    }

    throw "Cannot read Wi-Fi password for profile '$ProfileName'. Run PowerShell as a user that owns this saved Wi-Fi profile, or pass -WifiPassword manually."
}

function Get-LocalMqttHost {
    param([string]$PreferredInterfaceAlias = "")

    if ($PreferredInterfaceAlias) {
        $preferred = Get-NetIPConfiguration -InterfaceAlias $PreferredInterfaceAlias -ErrorAction SilentlyContinue |
            Where-Object { $_.IPv4Address } |
            ForEach-Object { $_.IPv4Address.IPAddress } |
            Where-Object { $_ -and $_ -notmatch "^127\." -and $_ -notmatch "^169\.254\." } |
            Select-Object -First 1

        if ($preferred) {
            return $preferred
        }
    }

    $addresses = Get-NetIPConfiguration |
        Where-Object { $_.IPv4DefaultGateway -and $_.IPv4Address } |
        ForEach-Object { $_.IPv4Address.IPAddress } |
        Where-Object { $_ -and $_ -notmatch "^127\." -and $_ -notmatch "^169\.254\." }

    if ($addresses) {
        return ($addresses | Select-Object -First 1)
    }

    $fallback = Get-NetIPAddress -AddressFamily IPv4 |
        Where-Object {
            $_.IPAddress -notmatch "^127\." -and
            $_.IPAddress -notmatch "^169\.254\." -and
            $_.PrefixOrigin -ne "WellKnown"
        } |
        Select-Object -ExpandProperty IPAddress -First 1

    if (!$fallback) {
        throw "Cannot determine PC IP address for MQTT. Pass -MqttHost manually."
    }

    return $fallback
}

function ConvertTo-PythonString {
    param([string]$Value)
    return '"' + ($Value.Replace('\', '\\').Replace('"', '\"')) + '"'
}

function Get-Masked {
    param([string]$Value)
    if (!$Value) {
        return "<empty>"
    }
    return "*" * [Math]::Min($Value.Length, 8)
}

function ConvertTo-CommandArgument {
    param([string]$Value)
    if ($Value -notmatch '[\s"]') {
        return $Value
    }
    return '"' + ($Value.Replace('\', '\\').Replace('"', '\"')) + '"'
}

function Invoke-MpRemote {
    param([string[]]$Arguments)

    $processInfo = [System.Diagnostics.ProcessStartInfo]::new()
    $processInfo.FileName = "python"
    $processInfo.UseShellExecute = $false
    $processInfo.RedirectStandardOutput = $false
    $processInfo.RedirectStandardError = $false
    $allArguments = @("-m", "mpremote", "connect", $ComPort) + $Arguments
    $processInfo.Arguments = ($allArguments | ForEach-Object { ConvertTo-CommandArgument $_ }) -join " "

    $process = [System.Diagnostics.Process]::new()
    $process.StartInfo = $processInfo
    $null = $process.Start()

    if (!$process.WaitForExit($MpremoteTimeoutSeconds * 1000)) {
        try { $process.Kill($true) } catch { }
        throw "mpremote timed out after $MpremoteTimeoutSeconds seconds on $ComPort. Close Serial Monitor/Thonny or unplug and plug Pico again."
    }

    if ($process.ExitCode -ne 0) {
        throw "mpremote failed with exit code $($process.ExitCode): python -m mpremote connect $ComPort $($Arguments -join ' ')"
    }
}

$root = Split-Path -Parent $PSScriptRoot
$picoDir = Join-Path $root "pico_w2"
$libDir = Join-Path $picoDir "lib"

if (!(Test-Path (Join-Path $picoDir "main.py"))) {
    throw "Pico source directory was not found: $picoDir"
}

try {
    python -m mpremote --help *> $null
}
catch {
    Write-Host "Installing mpremote..."
    Invoke-Native python -m pip install --user mpremote
}

if ($ComPort -eq "auto") {
    $ComPort = Get-PicoPort
}

$wifi = $null
if ($WifiSsid -eq "auto" -or $WifiPassword -eq "auto") {
    $wifi = Get-ConnectedWifiProfile
}
if ($WifiSsid -eq "auto") {
    $WifiSsid = $wifi.Ssid
}
if ($WifiPassword -eq "auto") {
    $WifiPassword = Get-WifiProfilePassword -ProfileName $wifi.Profile
}
if ($MqttHost -eq "auto") {
    $MqttHost = Get-LocalMqttHost -PreferredInterfaceAlias $(if ($wifi) { $wifi.InterfaceAlias } else { "" })
}

Write-Host "Using Pico port: $ComPort"
Write-Host "Using Wi-Fi: $WifiSsid"
Write-Host "Using Wi-Fi password: $(Get-Masked $WifiPassword)"
Write-Host "Using MQTT broker: ${MqttHost}:${MqttPort}"

$tempDir = Join-Path $env:TEMP ("pico_w2_upload_{0}" -f ([DateTimeOffset]::Now.ToUnixTimeSeconds()))
New-Item -ItemType Directory -Path $tempDir -Force | Out-Null
$configPath = Join-Path $tempDir "config.py"

$configText = @"
WIFI_SSID = $(ConvertTo-PythonString $WifiSsid)
WIFI_PASSWORD = $(ConvertTo-PythonString $WifiPassword)

MQTT_HOST = $(ConvertTo-PythonString $MqttHost)
MQTT_PORT = $MqttPort
MQTT_TOPIC_PREFIX = $(ConvertTo-PythonString $TopicPrefix)
DEVICE_ID = $(ConvertTo-PythonString $DeviceId)

JOYSTICK_X_ADC = $JoystickXAdc
JOYSTICK_Y_ADC = $JoystickYAdc
JOYSTICK_BUTTON_PIN = $JoystickButtonPin
JOYSTICK_BUTTON_PULL_UP = True

AUTO_CENTER = $(-not $NoAutoCenter)
CENTER_X = 32768
CENTER_Y = 32768
INVERT_X = $([bool]$InvertX)
INVERT_Y = $(-not $NoInvertY)
DEADZONE = 0.05

PUBLISH_INTERVAL_MS = 100
STATUS_INTERVAL_MS = 2000
CHANGE_THRESHOLD = 0.03
"@

$utf8NoBom = New-Object System.Text.UTF8Encoding -ArgumentList $false
[System.IO.File]::WriteAllText($configPath, $configText, $utf8NoBom)

try {
    $backupDir = Join-Path $picoDir ("backups\{0}" -f (Get-Date -Format "yyyyMMdd_HHmmss"))
    New-Item -ItemType Directory -Path $backupDir -Force | Out-Null

    Write-Host "Trying to backup existing Pico files..."
    try { Invoke-MpRemote @("fs", "cp", ":boot.py", (Join-Path $backupDir "boot.py")) } catch { Write-Host "No boot.py backup: $($_.Exception.Message)" }
    try { Invoke-MpRemote @("fs", "cp", ":main.py", (Join-Path $backupDir "main.py")) } catch { Write-Host "No main.py backup: $($_.Exception.Message)" }
    try { Invoke-MpRemote @("fs", "cp", ":config.py", (Join-Path $backupDir "config.py")) } catch { Write-Host "No config.py backup: $($_.Exception.Message)" }

    Write-Host "Uploading Pico W2 joystick MQTT app..."
    try { Invoke-MpRemote @("fs", "mkdir", ":lib") } catch { }
    Invoke-MpRemote @("fs", "cp", (Join-Path $picoDir "boot.py"), ":boot.py")
    Invoke-MpRemote @("fs", "cp", (Join-Path $picoDir "main.py"), ":main.py")
    Invoke-MpRemote @("fs", "cp", $configPath, ":config.py")
    Invoke-MpRemote @("fs", "cp", (Join-Path $libDir "simple_mqtt.py"), ":lib/simple_mqtt.py")

    Write-Host "Resetting Pico..."
    Invoke-MpRemote @("reset")
    Write-Host "Done. Pico will connect to Wi-Fi and publish joystick data via MQTT."
}
finally {
    Remove-Item -LiteralPath $tempDir -Recurse -Force -ErrorAction SilentlyContinue
}
