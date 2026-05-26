param(
    [string]$ComPort = "auto",
    [string]$WifiSsid = "auto",
    [string]$WifiPassword = "auto",
    [string]$MqttHost = "auto",
    [int]$MqttPort = 1883,
    [string]$DeviceId = "pico-joystick-01",
    [string]$TopicPrefix = "iot",
    [string]$ControllerAddress = "auto",
    [string]$ControllerName = "Wireless Controller",
    [string]$PicoBoard = "pico2_w",
    [switch]$BuildOnly,
    [switch]$NoFlash,
    [switch]$InstallDependencies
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

function Get-FirstCommandPath {
    param([string]$Name)
    $command = Get-Command $Name -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($command) {
        return $command.Source
    }
    return ""
}

function Find-CMake {
    $path = Get-FirstCommandPath "cmake"
    if ($path) {
        return $path
    }

    $candidates = @(
        "$env:ProgramFiles\CMake\bin\cmake.exe",
        "${env:ProgramFiles(x86)}\CMake\bin\cmake.exe",
        "$env:LocalAppData\Programs\CMake\bin\cmake.exe",
        "$env:LocalAppData\Programs\GNU Octave\Octave-11.1.0\mingw64\bin\cmake.exe"
    )

    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path $candidate)) {
            return $candidate
        }
    }

    $found = Get-ChildItem "$env:ProgramFiles", "${env:ProgramFiles(x86)}", "$env:LocalAppData\Programs" `
        -Recurse -Filter cmake.exe -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty FullName -First 1

    if ($found) {
        return $found
    }

    return ""
}

function Find-ArmGcc {
    $path = Get-FirstCommandPath "arm-none-eabi-gcc"
    if ($path) {
        return $path
    }

    $roots = @(
        "$env:ProgramFiles\Arm GNU Toolchain arm-none-eabi",
        "${env:ProgramFiles(x86)}\Arm GNU Toolchain arm-none-eabi",
        "${env:ProgramFiles(x86)}\GNU Arm Embedded Toolchain",
        "$env:LocalAppData\Programs"
    )

    foreach ($root in $roots) {
        if (!$root -or !(Test-Path $root)) {
            continue
        }
        $found = Get-ChildItem $root -Recurse -Filter arm-none-eabi-gcc.exe -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty FullName -First 1
        if ($found) {
            return $found
        }
    }

    return ""
}

function Ensure-Dependencies {
    $cmake = Find-CMake
    $armGcc = Find-ArmGcc

    if ((!$cmake -or !$armGcc) -and $InstallDependencies) {
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            if (!$cmake) {
                winget install --source winget --id Kitware.CMake -e --accept-package-agreements --accept-source-agreements
                $cmake = Find-CMake
            }
            if (!$armGcc) {
                winget install --source winget --id Arm.GnuArmEmbeddedToolchain -e --accept-package-agreements --accept-source-agreements
                $armGcc = Find-ArmGcc
            }
        }
    }

    if (!$cmake) {
        throw "CMake was not found. Install it or rerun this script with -InstallDependencies."
    }
    if (!$armGcc) {
        throw "arm-none-eabi-gcc was not found. Install Arm GNU Toolchain or rerun this script with -InstallDependencies."
    }

    $armBin = Split-Path -Parent $armGcc
    if (($env:Path -split ';') -notcontains $armBin) {
        $env:Path = "$armBin;$env:Path"
    }

    $cmakeBin = Split-Path -Parent $cmake
    if ((Test-Path (Join-Path $cmakeBin "gcc.exe")) -and (Test-Path (Join-Path $cmakeBin "g++.exe"))) {
        if (($env:Path -split ';') -notcontains $cmakeBin) {
            $env:Path = "$cmakeBin;$env:Path"
        }
    }

    return [PSCustomObject]@{
        CMake = $cmake
        ArmGcc = $armGcc
    }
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
        } elseif ($current.Count -gt 0) {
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

        $alias = ""
        $ssid = ""
        $profile = ""
        foreach ($line in $block) {
            if ($line -match "^\s*Name\s*:\s*(.+?)\s*$") {
                $alias = $Matches[1]
            } elseif ($line -match "^\s*SSID\s*:\s*(.+?)\s*$") {
                $ssid = $Matches[1]
            } elseif ($line -match "^\s*Profile\s*:\s*(.+?)\s*$") {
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

    throw "Cannot read Wi-Fi password for profile '$ProfileName'. Pass -WifiPassword manually."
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

    throw "Cannot determine PC IP address for MQTT. Pass -MqttHost manually."
}

function ConvertTo-BluetoothAddress {
    param([string]$Value)
    $clean = ($Value -replace "[:\-\s]", "").ToUpperInvariant()
    if ($clean.Length -ne 12) {
        throw "Invalid Bluetooth address: $Value"
    }
    return (($clean -split "(.{2})" | Where-Object { $_ }) -join ":")
}

function Get-ControllerAddress {
    if ($ControllerAddress -ne "auto") {
        return ConvertTo-BluetoothAddress $ControllerAddress
    }

    $memoryPath = Join-Path $root "bluetooth_controller.json"
    if (Test-Path $memoryPath) {
        $memory = Get-Content -LiteralPath $memoryPath -Raw | ConvertFrom-Json
        if ($memory.Address) {
            return ConvertTo-BluetoothAddress $memory.Address
        }
    }

    $device = Get-PnpDevice -PresentOnly |
        Where-Object {
            $_.FriendlyName -match [regex]::Escape($ControllerName) -and
            $_.InstanceId -match "BTHENUM\\DEV_([0-9A-Fa-f]{12})"
        } |
        Select-Object -First 1

    if (!$device) {
        throw "Bluetooth controller '$ControllerName' was not found on this PC. Pair it with Windows once, or pass -ControllerAddress."
    }

    $rawAddress = [regex]::Match($device.InstanceId, "DEV_([0-9A-Fa-f]{12})").Groups[1].Value
    return ConvertTo-BluetoothAddress $rawAddress
}

function Get-PicoPort {
    $pnpPorts = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |
        Where-Object {
            $_.Class -eq "Ports" -and
            ($_.InstanceId -match "VID_2E8A" -or $_.FriendlyName -match "Pico|USB Serial Device|Board CDC")
        } |
        Sort-Object FriendlyName

    foreach ($port in $pnpPorts) {
        if ($port.FriendlyName -match "\((COM\d+)\)") {
            return $Matches[1]
        }
    }

    $ports = Get-CimInstance Win32_SerialPort -ErrorAction SilentlyContinue |
        Where-Object { $_.PNPDeviceID -match "VID_2E8A" -or $_.Name -match "Pico|USB Serial Device|Board CDC" } |
        Sort-Object DeviceID

    if (!$ports) {
        return ""
    }

    return $ports[0].DeviceID
}

function Get-PicoBootDrive {
    Get-CimInstance Win32_LogicalDisk |
        Where-Object { $_.VolumeName -in @("RPI-RP2", "RP2350") } |
        Select-Object -ExpandProperty DeviceID -First 1
}

function Enter-BootloaderWithMpremote {
    if ($ComPort -eq "auto") {
        $ComPort = Get-PicoPort
    }
    if (!$ComPort) {
        return
    }

    $baudResetScript = @"
`$serial = [System.IO.Ports.SerialPort]::new('$ComPort', 1200, [System.IO.Ports.Parity]::None, 8, [System.IO.Ports.StopBits]::One)
`$serial.Open()
Start-Sleep -Milliseconds 150
`$serial.Close()
`$serial.Dispose()
"@

    $baudResetOut = Join-Path $env:TEMP "pico_baud_reset.out"
    $baudResetErr = Join-Path $env:TEMP "pico_baud_reset.err"
    Remove-Item -LiteralPath $baudResetOut, $baudResetErr -Force -ErrorAction SilentlyContinue

    try {
        $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($baudResetScript))
        $baudProcess = Start-Process `
            -FilePath "powershell" `
            -ArgumentList @("-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", $encoded) `
            -NoNewWindow `
            -RedirectStandardOutput $baudResetOut `
            -RedirectStandardError $baudResetErr `
            -PassThru

        if (!$baudProcess.WaitForExit(5000)) {
            Stop-Process -Id $baudProcess.Id -Force -ErrorAction SilentlyContinue
            Write-Host "1200-baud reset timed out on ${ComPort}; trying mpremote."
        } elseif ($baudProcess.ExitCode -eq 0) {
            Write-Host "Requested Pico BOOTSEL via 1200-baud reset on $ComPort."
            return
        } else {
            Write-Host "1200-baud reset did not work on ${ComPort}; trying mpremote."
        }
    } catch {
        Write-Host "1200-baud reset failed on ${ComPort}; trying mpremote."
    } finally {
        Remove-Item -LiteralPath $baudResetOut, $baudResetErr -Force -ErrorAction SilentlyContinue
    }

    $stdoutPath = Join-Path $env:TEMP "pico_mpremote_bootsel.out"
    $stderrPath = Join-Path $env:TEMP "pico_mpremote_bootsel.err"
    Remove-Item -LiteralPath $stdoutPath, $stderrPath -Force -ErrorAction SilentlyContinue

    try {
        $process = Start-Process `
            -FilePath "python" `
            -ArgumentList @("-m", "mpremote", "connect", $ComPort, "exec", "import machine; machine.bootloader()") `
            -NoNewWindow `
            -RedirectStandardOutput $stdoutPath `
            -RedirectStandardError $stderrPath `
            -PassThru

        if (!$process.WaitForExit(7000)) {
            Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
            Write-Host "mpremote timed out while switching Pico to BOOTSEL; continuing."
            return
        }

        if ($process.ExitCode -ne 0) {
            Write-Host "Pico serial disappeared while switching to BOOTSEL; continuing."
        }
    } catch {
        Write-Host "Could not switch Pico to BOOTSEL over mpremote; continuing: $($_.Exception.Message)"
    } finally {
        Remove-Item -LiteralPath $stdoutPath, $stderrPath -Force -ErrorAction SilentlyContinue
    }
}

function Wait-PicoBootDrive {
    param([int]$TimeoutSeconds = 25)

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        $drive = Get-PicoBootDrive
        if ($drive) {
            return $drive
        }
        Start-Sleep -Milliseconds 500
    } while ((Get-Date) -lt $deadline)

    return ""
}

function Ensure-PicoSdk {
    $sdkPath = Join-Path $root ".tools\pico-sdk"
    if (!(Test-Path $sdkPath)) {
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $sdkPath) | Out-Null
        $null = Invoke-Native git clone --depth 1 https://github.com/raspberrypi/pico-sdk.git $sdkPath
    }

    $null = Invoke-Native git -C $sdkPath submodule update --init --depth 1
    return $sdkPath
}

function Get-Masked {
    param([string]$Value)
    if (!$Value) {
        return "<empty>"
    }
    return "*" * [Math]::Min($Value.Length, 8)
}

$root = Split-Path -Parent $PSScriptRoot
$sourceDir = Join-Path $root "pico_w2_bluetooth"
$buildDir = Join-Path $sourceDir "build"

if (!(Test-Path (Join-Path $sourceDir "CMakeLists.txt"))) {
    throw "Bluetooth Pico source directory was not found: $sourceDir"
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

$controller = Get-ControllerAddress
$tools = Ensure-Dependencies
$sdkPath = Ensure-PicoSdk

Write-Host "Using CMake: $($tools.CMake)"
Write-Host "Using ARM GCC: $($tools.ArmGcc)"
Write-Host "Using Pico SDK: $sdkPath"
Write-Host "Using Pico board: $PicoBoard"
Write-Host "Using Wi-Fi: $WifiSsid"
Write-Host "Using Wi-Fi password: $(Get-Masked $WifiPassword)"
Write-Host "Using MQTT broker: ${MqttHost}:${MqttPort}"
Write-Host "Using Bluetooth controller: $ControllerName $controller"

New-Item -ItemType Directory -Force -Path $buildDir | Out-Null

$env:PICO_SDK_PATH = $sdkPath

Invoke-Native $tools.CMake `
    -S $sourceDir `
    -B $buildDir `
    -G Ninja `
    "-DPICO_BOARD=$PicoBoard" `
    "-DPICO_SDK_PATH=$sdkPath" `
    "-DWIFI_SSID=$WifiSsid" `
    "-DWIFI_PASSWORD=$WifiPassword" `
    "-DMQTT_SERVER=$MqttHost" `
    "-DMQTT_PORT=$MqttPort" `
    "-DMQTT_TOPIC_PREFIX=$TopicPrefix" `
    "-DMQTT_DEVICE_ID=$DeviceId" `
    "-DBT_CONTROLLER_ADDRESS=$controller" `
    "-DBT_CONTROLLER_NAME=$ControllerName"

Invoke-Native $tools.CMake --build $buildDir --target pico_w2_bt_mqtt

$uf2 = Join-Path $buildDir "pico_w2_bt_mqtt.uf2"
if (!(Test-Path $uf2)) {
    throw "Build completed, but UF2 was not found: $uf2"
}

Write-Host "Built UF2: $uf2"

if ($BuildOnly -or $NoFlash) {
    return
}

$drive = Get-PicoBootDrive
if (!$drive) {
    Enter-BootloaderWithMpremote
    $drive = Wait-PicoBootDrive
}

if (!$drive) {
    throw "Pico BOOTSEL drive was not found. Hold BOOTSEL while plugging Pico in, then rerun this script."
}

Copy-Item -LiteralPath $uf2 -Destination "$drive\" -Force
Write-Host "Flashed Pico with Bluetooth HID MQTT firmware."
