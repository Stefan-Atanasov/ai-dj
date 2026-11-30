# One-time admin setup: lets the tablet and guests' phones reach the request server.
# Run in an ADMIN PowerShell:  powershell -ExecutionPolicy Bypass -File C:\AI-DJ\setup_admin.ps1
if (-not (Get-NetFirewallRule -DisplayName 'AI-DJ request server (TCP 8000)' -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -DisplayName 'AI-DJ request server (TCP 8000)' -Direction Inbound -Protocol TCP `
        -LocalPort 8000 -Action Allow -Profile Private | Out-Null
    Write-Host 'Firewall rule added (Private networks only).'
} else { Write-Host 'Firewall rule already exists.' }
Get-NetConnectionProfile | Format-Table InterfaceAlias, Name, NetworkCategory
Write-Host 'Your party Wi-Fi must show NetworkCategory = Private.'
