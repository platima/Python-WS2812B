# WS2812B LED Controller - PowerShell Client
# Uses native PowerShell cmdlets (Invoke-WebRequest) - no dependencies!
# Works in Windows PowerShell 5.1 and PowerShell 7+.
# (Keep this file plain ASCII: Windows PowerShell 5.1 misreads UTF-8 files that have no BOM.)
#
# Usage examples:
#   .\example_client.ps1 -Color red
#   .\example_client.ps1 -R 255 -G 128 -B 0
#   .\example_client.ps1 -R 255              # Change red only, keep green and blue
#   .\example_client.ps1 -Off
#   .\example_client.ps1 -Health
#   .\example_client.ps1 -Rainbow
#   .\example_client.ps1 -Breathe
#
# If Windows PowerShell refuses to run scripts, use:
#   powershell -ExecutionPolicy Bypass -File .\example_client.ps1 -Color red
#
# The controller address comes from -Url, else the LED_CONTROLLER_URL environment variable,
# else http://localhost:8080.
# Exit code: 0 on success, 1 if the controller can't be reached or reports an error, 2 for invalid input.

param(
    [string]$Color,
    [string]$R,
    [string]$G,
    [string]$B,
    [switch]$Off,
    [switch]$Health,
    [switch]$Rainbow,
    [switch]$Breathe,
    [string]$BreatheColor = "white",
    [string]$Url = $(if ($env:LED_CONTROLLER_URL) { $env:LED_CONTROLLER_URL } else { "http://localhost:8080" })
)

# Tolerate fields that are missing from a response, even if the caller has strict mode on
Set-StrictMode -Off

# Symbols are built at runtime so this file stays plain ASCII
$Tick       = [string][char]0x2713                 # check mark
$Cross      = [string][char]0x2717                 # ballot X
$StopSign   = [string][char]0x23F9                 # stop button
$Degree     = [string][char]0x00B0                 # degree sign
$RainbowSym = [char]::ConvertFromUtf32(0x1F308)    # rainbow
$WindSym    = [char]::ConvertFromUtf32(0x1F4A8)    # dash (wind)

# Windows PowerShell 5.1's progress bar makes every Invoke-WebRequest much slower
$ProgressPreference = 'SilentlyContinue'

# Colour presets
$ColorPresets = @{
    "red"     = @(255, 0, 0)
    "green"   = @(0, 255, 0)
    "blue"    = @(0, 0, 255)
    "white"   = @(255, 255, 255)
    "yellow"  = @(255, 255, 0)
    "cyan"    = @(0, 255, 255)
    "magenta" = @(255, 0, 255)
    "orange"  = @(255, 165, 0)
    "purple"  = @(128, 0, 128)
    "pink"    = @(255, 192, 203)
    "off"     = @(0, 0, 0)
}
$PresetList = ($ColorPresets.Keys | Sort-Object) -join ', '

function Invoke-LEDRequest {
    # GET a controller path and return the response body.
    # Throws a readable message if the controller can't be reached or returns an error.
    param([string]$Path)

    try {
        $response = Invoke-WebRequest -Uri "$Url$Path" -Method Get -TimeoutSec 5 -UseBasicParsing
        return $response.Content
    }
    catch {
        $err = $_
        $httpResponse = $err.Exception.Response
        if ($null -eq $httpResponse) {
            throw "Cannot reach controller at ${Url}: $($err.Exception.Message)"
        }

        # The controller answered with an error status; it explains why as {"error": "message"}
        $code = [int]$httpResponse.StatusCode
        $message = $null
        if ($err.ErrorDetails -and $err.ErrorDetails.Message) {
            try { $message = (ConvertFrom-Json -InputObject $err.ErrorDetails.Message -ErrorAction Stop).error } catch { }
        }
        if (-not $message) {
            # No JSON error message; use the standard reason instead, e.g. "Service Unavailable"
            # (ReasonPhrase is PowerShell 7, StatusDescription is Windows PowerShell 5.1)
            $message = if ($httpResponse.ReasonPhrase) { $httpResponse.ReasonPhrase } else { $httpResponse.StatusDescription }
        }
        throw "Controller returned HTTP ${code}: $message"
    }
}

function Set-LEDColor {
    # Sets all LEDs. A channel that isn't given keeps its last value.
    # Returns $true on success. Errors are always shown; -Quiet skips the success message.
    param(
        [Nullable[int]]$Red,
        [Nullable[int]]$Green,
        [Nullable[int]]$Blue,
        [switch]$Quiet
    )

    $query = @()
    if ($null -ne $Red)   { $query += "r=$Red" }
    if ($null -ne $Green) { $query += "g=$Green" }
    if ($null -ne $Blue)  { $query += "b=$Blue" }

    try {
        $null = Invoke-LEDRequest "/update?$($query -join '&')"
    }
    catch {
        Write-Host "$Cross $($_.Exception.Message)" -ForegroundColor Red
        return $false
    }

    if (-not $Quiet) {
        $shown = foreach ($value in $Red, $Green, $Blue) { if ($null -eq $value) { '-' } else { $value } }
        Write-Host "$Tick Set LEDs to RGB($($shown -join ', '))" -ForegroundColor Green
    }
    return $true
}

function Get-LEDHealth {
    # Shows the controller's health status. Returns $true if it could be fetched.
    try {
        $content = Invoke-LEDRequest "/health"
    }
    catch {
        Write-Host "$Cross $($_.Exception.Message)" -ForegroundColor Red
        Write-Host "Make sure the LED controller is running at $Url" -ForegroundColor Yellow
        return $false
    }

    $health = $null
    if ($content) {
        try { $health = ConvertFrom-Json -InputObject $content -ErrorAction Stop } catch { }
    }
    if ($null -eq $health -or $null -eq $health.status) {
        Write-Host "$Cross $Url/health didn't return the expected JSON - is this an LED controller?" -ForegroundColor Red
        return $false
    }

    # current_color is null when the LEDs aren't all the same colour
    if ($null -ne $health.current_color) {
        $currentColor = "R=$($health.current_color.r) G=$($health.current_color.g) B=$($health.current_color.b)"
    } elseif ($health.leds) {
        $currentColor = "mixed ($(@($health.leds | Sort-Object -Unique).Count) different colours)"
    } else {
        $currentColor = "mixed"
    }
    $statusColor = if ($health.status -eq "ok") { "Green" } else { "Yellow" }

    Write-Host "`n==================================================" -ForegroundColor Cyan
    Write-Host "LED Controller Health Status" -ForegroundColor Cyan
    Write-Host "==================================================" -ForegroundColor Cyan
    Write-Host "Status:           $($health.status)" -ForegroundColor $statusColor
    if ($health.last_error) {
        Write-Host "Last Error:       $($health.last_error)" -ForegroundColor Yellow
    }
    Write-Host "Server Uptime:    $($health.server_uptime)"
    Write-Host "Updates:          $($health.updates_processed)"
    Write-Host "LEDs:             $($health.num_leds)"
    Write-Host "Current Colour:   $currentColor"
    Write-Host "`nSystem Info:" -ForegroundColor Yellow
    Write-Host "Platform:         $($health.system.platform) $($health.system.platform_release)"
    Write-Host "Python:           $($health.system.python_version)"
    Write-Host "CPU Count:        $($health.system.cpu_count)"

    if ($health.system.memory) {
        Write-Host "Memory Used:      $($health.system.memory.used_percent)%"
        Write-Host "Memory Available: $($health.system.memory.available_mb) MB"
    }

    if ($health.system.load_average) {
        Write-Host "Load Average:     $($health.system.load_average -join ', ')"
    }

    if ($null -ne $health.system.cpu_temp_c) {
        Write-Host "CPU Temperature:  $($health.system.cpu_temp_c)$($Degree)C"
    }

    if ($health.system.system_uptime) {
        Write-Host "System Uptime:    $($health.system.system_uptime)"
    }

    Write-Host "==================================================" -ForegroundColor Cyan
    return $true
}

function Start-RainbowCycle {
    # Runs until Ctrl+C. Returns $false if an update fails.
    Write-Host "`n$RainbowSym Rainbow cycle (Press Ctrl+C to stop)..." -ForegroundColor Magenta

    $colors = @(
        @(255, 0, 0),      # Red
        @(255, 127, 0),    # Orange
        @(255, 255, 0),    # Yellow
        @(0, 255, 0),      # Green
        @(0, 0, 255),      # Blue
        @(75, 0, 130),     # Indigo
        @(148, 0, 211)     # Violet
    )

    $failed = $false
    try {
        while (-not $failed) {
            foreach ($color in $colors) {
                if (-not (Set-LEDColor -Red $color[0] -Green $color[1] -Blue $color[2] -Quiet)) {
                    $failed = $true
                    break
                }
                Start-Sleep -Milliseconds 100
            }
        }
    }
    finally {
        # Ctrl+C stops the script with an exception that only 'finally' gets to see
        Write-Host "`n$StopSign Stopped" -ForegroundColor Yellow
    }
    return -not $failed
}

function Start-BreathingEffect {
    # Runs until Ctrl+C. Returns $false if an update fails.
    param(
        [int[]]$Color = @(255, 255, 255)
    )

    Write-Host "`n$WindSym Breathing effect with RGB($($Color -join ', ')) (Press Ctrl+C to stop)..." -ForegroundColor Cyan

    $steps = 20
    $delay = 50

    # Fade in, then back out
    $levels = @(0..$steps) + @($steps..0)

    $failed = $false
    try {
        while (-not $failed) {
            foreach ($i in $levels) {
                $brightness = $i / $steps
                $r = [int]($Color[0] * $brightness)
                $g = [int]($Color[1] * $brightness)
                $b = [int]($Color[2] * $brightness)
                if (-not (Set-LEDColor -Red $r -Green $g -Blue $b -Quiet)) {
                    $failed = $true
                    break
                }
                Start-Sleep -Milliseconds $delay
            }
        }
    }
    finally {
        # Ctrl+C stops the script with an exception that only 'finally' gets to see
        Write-Host "`n$StopSign Stopped" -ForegroundColor Yellow
    }
    return -not $failed
}

function Show-Usage {
    Write-Host "`nWS2812B LED Controller - PowerShell Client" -ForegroundColor Cyan
    Write-Host "==========================================" -ForegroundColor Cyan
    Write-Host "`nController: $Url"
    Write-Host "`nUsage:" -ForegroundColor Yellow
    Write-Host "  Set colour by name:"
    Write-Host "    .\example_client.ps1 -Color <preset>" -ForegroundColor Gray
    Write-Host "`n  Set colour by RGB values (leave one out to keep that channel as it is):"
    Write-Host "    .\example_client.ps1 -R <0-255> -G <0-255> -B <0-255>" -ForegroundColor Gray
    Write-Host "`n  Special commands:"
    Write-Host "    .\example_client.ps1 -Off              # Turn LEDs off" -ForegroundColor Gray
    Write-Host "    .\example_client.ps1 -Health           # Show health status" -ForegroundColor Gray
    Write-Host "    .\example_client.ps1 -Rainbow          # Rainbow cycle animation" -ForegroundColor Gray
    Write-Host "    .\example_client.ps1 -Breathe          # Breathing effect (white)" -ForegroundColor Gray
    Write-Host "    .\example_client.ps1 -Breathe -BreatheColor red" -ForegroundColor Gray
    Write-Host "`n  Custom URL (or set the LED_CONTROLLER_URL environment variable):"
    Write-Host "    .\example_client.ps1 -Color red -Url http://192.168.1.100:8080" -ForegroundColor Gray
    Write-Host "`nAvailable colour presets:" -ForegroundColor Yellow
    foreach ($preset in $ColorPresets.Keys | Sort-Object) {
        Write-Host "  - $preset"
    }
    Write-Host "`nExamples:" -ForegroundColor Yellow
    Write-Host "  .\example_client.ps1 -Color red"
    Write-Host "  .\example_client.ps1 -R 255 -G 128 -B 0"
    Write-Host "  .\example_client.ps1 -Rainbow"
    Write-Host "  .\example_client.ps1 -Health"
}

# Main logic
$Url = $Url.Trim().TrimEnd('/')
$parsedUrl = $null
if (-not [uri]::TryCreate($Url, 'Absolute', [ref]$parsedUrl) -or $parsedUrl.Scheme -notin 'http', 'https' -or -not $parsedUrl.Host -or $parsedUrl.Query -or $parsedUrl.Fragment) {
    Write-Host "$Cross Invalid controller URL '$Url' - expected something like http://192.168.1.100:8080" -ForegroundColor Red
    exit 2
}

# -R, -G and -B are optional individually; check the ones that were given
$rgb = @{}
foreach ($channel in 'R', 'G', 'B') {
    if ($PSBoundParameters.ContainsKey($channel)) {
        $value = 0
        if (-not [int]::TryParse($PSBoundParameters[$channel], [ref]$value) -or $value -lt 0 -or $value -gt 255) {
            Write-Host "$Cross Invalid value for -${channel}: $($PSBoundParameters[$channel]) (use a whole number from 0 to 255)" -ForegroundColor Red
            exit 2
        }
        $rgb[$channel] = $value
    }
}

$ok = $true
if ($Health) {
    $ok = Get-LEDHealth
}
elseif ($Rainbow) {
    $ok = Start-RainbowCycle
}
elseif ($Breathe) {
    if ($ColorPresets.ContainsKey($BreatheColor.ToLower())) {
        $ok = Start-BreathingEffect -Color $ColorPresets[$BreatheColor.ToLower()]
    } else {
        Write-Host "Unknown colour preset: $BreatheColor" -ForegroundColor Red
        Write-Host "Available presets: $PresetList"
        exit 2
    }
}
elseif ($Off) {
    $ok = Set-LEDColor -Red 0 -Green 0 -Blue 0
}
elseif ($Color) {
    $colorLower = $Color.ToLower()
    if ($ColorPresets.ContainsKey($colorLower)) {
        $preset = $ColorPresets[$colorLower]
        $ok = Set-LEDColor -Red $preset[0] -Green $preset[1] -Blue $preset[2]
    } else {
        Write-Host "Unknown colour preset: $Color" -ForegroundColor Red
        Write-Host "Available presets: $PresetList"
        exit 2
    }
}
elseif ($rgb.Count -gt 0) {
    $ok = Set-LEDColor -Red $rgb['R'] -Green $rgb['G'] -Blue $rgb['B']
}
else {
    Show-Usage
}

if ($ok) { exit 0 } else { exit 1 }
