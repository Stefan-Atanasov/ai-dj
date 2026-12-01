# Starts the AI DJ. Default = render-ahead player (plays itself, gapless, rendered stem transitions; no Mixxx).
# Run:  powershell -ExecutionPolicy Bypass -File C:\AI-DJ\start_party.ps1 [-Conveyor] [-Mixxx]
#   -Conveyor  also pull finished Colab analyses into the library while the party runs (own window)
#   -Mixxx     old mode: Mixxx + loopMIDI + autopilot.py (live Mixxx blends) - fallback only
param([switch]$Conveyor, [switch]$Mixxx)
$ErrorActionPreference = 'Stop'
$root = 'C:\AI-DJ'
$py = "$root\.venv\Scripts\python.exe"
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUNBUFFERED = '1'
# Python writes UTF-8; PowerShell 5.1 decodes a native program's output with the console codepage, so the logs
# had 'ÔÇô' for '–' and garbled Cyrillic (12-01 live start)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Test-Running($pattern) {
    [bool](Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like $pattern })
}

# 0) only one DJ at a time
if ((Test-Running '*player.py*') -or (Test-Running '*autopilot.py*')) {
    Write-Host 'A DJ (player.py or autopilot.py) is already running - not starting a second one.' -ForegroundColor Yellow
    exit 0
}

if ($Mixxx) {
    # loopMIDI port + Mixxx (responding) - only the old mode needs them
    $ports = & $py -c "import mido; print('|'.join(mido.get_input_names()))"
    if ($ports -notmatch 'AI-DJ') {
        Write-Host "! No 'AI-DJ' MIDI port. Open loopMIDI, type AI-DJ, click +, then re-run." -ForegroundColor Yellow
        Start-Process 'C:\Program Files (x86)\Tobias Erichsen\loopMIDI\loopMIDI.exe' -ErrorAction SilentlyContinue
        exit 1
    }
    $m = Get-Process mixxx -ErrorAction SilentlyContinue
    if ($m -and -not $m.Responding) { Stop-Process -Name mixxx -Force; Start-Sleep 2; $m = $null }
    if (-not $m) {
        Start-Process 'C:\Program Files\Mixxx\mixxx.exe'
        for ($i = 0; $i -lt 60; $i++) {
            Start-Sleep 1
            $m = Get-Process mixxx -ErrorAction SilentlyContinue
            if ($m -and $m.MainWindowTitle -and $m.Responding) { break }
        }
        Start-Sleep 3
    }
} else {
    # the player owns the speakers: Mixxx must not play at the same time
    if (Get-Process mixxx -ErrorAction SilentlyContinue) {
        Write-Host 'Closing Mixxx (the render-ahead player plays the music itself)'
        Stop-Process -Name mixxx -Force
    }
    & $py "$root\scripts\mixxx_output.py" --check 2>$null
}

# request server + booth in its own window (once)
if (-not (Test-Running '*server.py*')) {
    # its window AND data\server_live.log (UTF-8, as the watchdog's restarts write it); no -NoExit: the log keeps
    # the output, and dead windows piled up after watchdog restarts (12-01 review). NO double quotes inside this
    # -Command string: Windows PowerShell 5.1 strips them on the way to the child (12-01 live start: the window died
    # at once, the watchdog had to start the server); tests\test_start_party.ps1
    Start-Process powershell -ArgumentList '-Command', "`$env:PYTHONIOENCODING='utf-8'; `$env:PYTHONUNBUFFERED='1'; [Console]::OutputEncoding = [System.Text.Encoding]::UTF8; `$u = New-Object System.Text.UTF8Encoding `$false; & '$py' '$root\app\server.py' 2>&1 | ForEach-Object { `$l = [string]`$_; `$l; [IO.File]::AppendAllText('$root\data\server_live.log', `$l + [Environment]::NewLine, `$u) }"
    Start-Sleep -Seconds 3
}

# optional: Colab conveyor (stems + analysis from Google Drive)
if ($Conveyor -and -not (Test-Running '*colab_pull.py*')) {
    Start-Process powershell -ArgumentList '-Command', "`$env:PYTHONIOENCODING='utf-8'; Set-Location '$root\scripts'; & '$py' colab_pull.py"
}

# links for the phones
$ip = (Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq 'Up' } |
       Select-Object -First 1).IPv4Address.IPAddress   # the Wi-Fi/LAN guests share (not the hotspot adapter)
$key = (Get-Content "$root\data\booth_key.txt" -Raw).Trim()
Write-Host ''
Write-Host "Guests (requests):  http://${ip}:8000/      QR code: http://${ip}:8000/qr" -ForegroundColor Cyan
Write-Host "Booth (you only):   http://${ip}:8000/dj   (code: data\booth_key.txt)" -ForegroundColor Cyan
Write-Host ''

# the DJ in this window; if it ever exits it restarts and resumes the same song (Ctrl+C twice to stop)
$dj = if ($Mixxx) { 'autopilot.py' } else { 'player.py' }
Remove-Item "$root\data\party_off" -ErrorAction SilentlyContinue
if (-not $Mixxx -and -not (Test-Running '*watchdog.py*')) {
    # restarts the player if the MUSIC stops (a hang keeps the process alive: this loop alone can't see it),
    # and the request server if it stops answering. Log: data\watchdog.log
    Start-Process $py -ArgumentList "$root\scripts\watchdog.py" -WindowStyle Hidden `
        -RedirectStandardOutput "$root\data\watchdog_out.log" -RedirectStandardError "$root\data\watchdog_out.err"
}
Write-Host "DJ running ($dj) + watchdog. Ctrl+C twice to stop." -ForegroundColor Green
Set-Location "$root\scripts"
try {
    # the console AND data\<dj>_live.log (UTF-8, like the watchdog's restarts): a normal start wrote no log (12-01 review)
    $logf = "$root\data\" + ($dj -replace '\.py$', '') + "_live.log"
    $utf8 = New-Object System.Text.UTF8Encoding $false
    while ($true) {
        # 'Continue' + catch around the player: under 'Stop', PowerShell 5.1 turns the FIRST line the player writes
        # to stderr (via 2>&1) into a terminating NativeCommandError - the loop ended, the finally below set
        # party_off and the watchdog stood down (12-01 live: a player restart = 27 s of silence). tests\test_start_party.ps1
        $ErrorActionPreference = 'Continue'
        try {
            & $py "$root\scripts\$dj" 2>&1 | ForEach-Object { $l = [string]$_; $l; [IO.File]::AppendAllText($logf, $l + [Environment]::NewLine, $utf8) }
        } catch { Write-Host "player pipe: $_" -ForegroundColor Yellow }
        $ErrorActionPreference = 'Stop'
        # stop_party.ps1 sets party_off and kills the player: don't bring it back 2 s later (12-01 review)
        if (Test-Path "$root\data\party_off") { Write-Host 'party_off set - not restarting.' -ForegroundColor Green; break }
        Write-Host "$dj exited ($LASTEXITCODE) - restarting in 2 s (Ctrl+C to stop)" -ForegroundColor Yellow
        Start-Sleep 2
    }
} finally {
    New-Item -ItemType File -Force "$root\data\party_off" | Out-Null   # Ctrl+C = party over: watchdog stands down
}
