# One-time setup inside the Windows VM. Run in an ADMIN PowerShell, after Hangul is installed:
#   Set-ExecutionPolicy -Scope Process Bypass; .\setup-windows.ps1 -MacPublicKey "ssh-ed25519 AAAA... user@mac"
# Does: Python + pywin32, OpenSSH server (key login), C:\hwpx folders + worker, worker autostart at logon.
# Manual steps it prints at the end: Hangul security module DLL, auto-logon.
param([Parameter(Mandatory = $true)][string]$MacPublicKey)
$ErrorActionPreference = "Stop"

Write-Host "== Python"
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    winget install -e --id Python.Python.3.12 --scope machine --accept-package-agreements --accept-source-agreements
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}
python -m pip install --upgrade pip pywin32

Write-Host "== OpenSSH server"
Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0 | Out-Null
Set-Service sshd -StartupType Automatic
Start-Service sshd
# Admin accounts read keys from administrators_authorized_keys, not ~/.ssh.
$ak = "C:\ProgramData\ssh\administrators_authorized_keys"
Add-Content -Path $ak -Value $MacPublicKey
icacls $ak /inheritance:r /grant "Administrators:F" /grant "SYSTEM:F" | Out-Null
# Password login off (keys only).
(Get-Content C:\ProgramData\ssh\sshd_config) -replace '^#?PasswordAuthentication.*', 'PasswordAuthentication no' |
    Set-Content C:\ProgramData\ssh\sshd_config
Restart-Service sshd

Write-Host "== C:\hwpx + worker"
New-Item -ItemType Directory -Force C:\hwpx\inbox, C:\hwpx\outbox, C:\hwpx\done | Out-Null
Copy-Item "$PSScriptRoot\hwp_worker.py" C:\hwpx\hwp_worker.py -Force

Write-Host "== worker autostart (in the logged-in session; COM needs the desktop)"
$py = (Get-Command pythonw).Source
$act = New-ScheduledTaskAction -Execute $py -Argument "C:\hwpx\hwp_worker.py"
$trg = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$set = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "hwpx-worker" -Action $act -Trigger $trg -Settings $set -RunLevel Limited -Force | Out-Null
Start-ScheduledTask -TaskName "hwpx-worker"

$ip = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -like "192.168.*" } | Select-Object -First 1).IPAddress
Write-Host ""
Write-Host "Done. VM address for the Mac's ~/.ssh/config: $ip  (user: $env:USERNAME)"
Write-Host "MANUAL STEPS:"
Write-Host " 1. Hangul security module: download 'FilePathCheckerModule' (보안 모듈) from developer.hancom.com (한/글 오토메이션),"
Write-Host "    unzip to C:\hwpx\module\, then run:"
Write-Host "    New-Item -Force 'HKCU:\Software\HNC\HwpAutomation\Modules' | New-ItemProperty -Name FilePathCheckerModule -Value 'C:\hwpx\module\FilePathCheckerModuleExample.dll' -Force"
Write-Host " 2. Auto-logon (so the worker runs after a reboot): Sysinternals Autologon, or netplwiz."
Write-Host " 3. Power: never sleep (Settings > System > Power)."
