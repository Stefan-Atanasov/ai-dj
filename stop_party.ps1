# Ends the party: tells the watchdog to stand down, then stops the player, watchdog and conveyor.
# The request server keeps running (close its window, or add -All to stop it too).
# Run:  powershell -ExecutionPolicy Bypass -File C:\AI-DJ\stop_party.ps1 [-All]
param([switch]$All)
$root = 'C:\AI-DJ'
New-Item -ItemType File -Force "$root\data\party_off" | Out-Null
$names = @('watchdog.py', 'player.py', 'autopilot.py', 'colab_pull.py')
if ($All) { $names += 'server.py' }
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object {
    $cl = $_.CommandLine; $names | Where-Object { $cl -like "*$_*" }
} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Write-Host 'Party stopped.' -ForegroundColor Green
