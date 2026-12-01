# start_party.ps1 log pipes (12-01 live start): the server window's -Command string died at once (PowerShell 5.1
# strips double quotes inside Start-Process arguments) and both logs had garbled Cyrillic (console codepage).
# Runs the EXACT server launch line, the player pipe and the restart loop against a stand-in in a temp folder.
# 12-01 live: under 'Stop' the first stderr line of the player ended the loop and set party_off.
# Run: powershell -NoProfile -ExecutionPolicy Bypass -File tests\test_start_party.ps1   (exit 0 = ok)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$sp = Join-Path (Split-Path -Parent $here) 'start_party.ps1'
$py = Join-Path (Split-Path -Parent $here) '.venv\Scripts\python.exe'
$root = Join-Path $env:TEMP ('aidj_sp_' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force "$root\app", "$root\data" | Out-Null
# the stand-in prints Cyrillic built from code points (this file's own encoding can't spoil it)
$stub = "import sys, time; t = ''.join(map(chr, [1052, 1077, 1088, 1094, 1077, 1076, 1077, 1089])); print('up ' + t + ' ' + chr(8211)); print('err ' + t, file=sys.stderr)"
[IO.File]::WriteAllText("$root\app\server.py", $stub, (New-Object System.Text.UTF8Encoding $false))
$want = -join ([char[]](1052, 1077, 1088, 1094, 1077, 1076, 1077, 1089))
$fail = 0

# 1) the server window: the launch line exactly as start_party.ps1 has it
$line = @(Get-Content $sp -Encoding UTF8 | Where-Object { $_ -match "server_live\.log', " })[0]
$cmd = Invoke-Expression $line.Substring($line.IndexOf("'-Command', ") + 12).Trim()
$env:PYTHONIOENCODING = 'utf-8'
Start-Process powershell -ArgumentList '-NoProfile', '-Command', $cmd -Wait -WindowStyle Hidden
$log = if (Test-Path "$root\data\server_live.log") { [IO.File]::ReadAllText("$root\data\server_live.log", [Text.Encoding]::UTF8) } else { '' }
if ($log -notmatch "up $want" -or $log -notmatch "err $want" -or $log -notmatch [char]8211) { Write-Host "FAIL server window log: [$log]"; $fail = 1 }
else { Write-Host 'ok: server window starts and logs stdout + stderr in UTF-8' }

# 2) the player pipe (in-process, like the DJ loop) after the script's console encoding line
$enc = @(Get-Content $sp -Encoding UTF8 | Where-Object { $_ -match '^\[Console\]::OutputEncoding' })[0]
if (-not $enc) { Write-Host 'FAIL start_party.ps1 does not set [Console]::OutputEncoding'; $fail = 1 }
else {
    Invoke-Expression $enc
    $logf = "$root\data\player_live.log"
    $utf8 = New-Object System.Text.UTF8Encoding $false
    $ErrorActionPreference = 'Continue'
    & $py "$root\app\server.py" 2>&1 | ForEach-Object { $l = "$_"; [IO.File]::AppendAllText($logf, $l + "`r`n", $utf8) }
    $pl = [IO.File]::ReadAllText($logf, [Text.Encoding]::UTF8)
    if ($pl -notmatch "up $want" -or $pl -notmatch [char]8211) { Write-Host "FAIL player log: [$pl]"; $fail = 1 }
    else { Write-Host 'ok: player pipe logs UTF-8' }
}
# 3) the restart loop survives a player that writes to stderr and exits: the loop body exactly as in start_party
$sp_text = [IO.File]::ReadAllText($sp, [Text.Encoding]::UTF8)
$i0 = $sp_text.IndexOf('    while ($true) {'); $i1 = $sp_text.IndexOf('} finally {', $i0)
$body = $sp_text.Substring($i0, $i1 - $i0)
$body = $body.Replace('& $py "$root\scripts\$dj"', '& $py "$root\app\server.py"').Replace('Start-Sleep 2', '$script:runs++; if ($script:runs -ge 3) { break }')
$script:runs = 0; $dj = 'stub.py'; $logf = "$root\data\loop.log"; $utf8 = New-Object System.Text.UTF8Encoding $false
$ErrorActionPreference = 'Stop'
$ended = $true
try { Invoke-Expression $body; $ended = $false } catch { Write-Host "loop threw: $_" }
if ($ended -or $script:runs -lt 3) { Write-Host "FAIL restart loop ended after $($script:runs) run(s)"; $fail = 1 }
else { Write-Host 'ok: the restart loop keeps restarting a player that writes to stderr' }
Remove-Item -Recurse -Force $root
exit $fail
