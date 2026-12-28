# Runs the ntfy notifier in the foreground so Task Scheduler owns the process lifetime.
# Registered as scheduled task "LocalLLM-Notify" (at logon).

$ErrorActionPreference = "Stop"

$logDir = "$PSScriptRoot\logs"
if (!(Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"

# Process-level redirection; see serve-opencode.ps1 for why PS operators are avoided.
$proc = Start-Process `
    -FilePath "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe" `
    -ArgumentList "-u","$PSScriptRoot\notify-watcher.py" `
    -WorkingDirectory $PSScriptRoot `
    -RedirectStandardOutput "$logDir\notify-$stamp.out.log" `
    -RedirectStandardError  "$logDir\notify-$stamp.err.log" `
    -WindowStyle Hidden -PassThru

$proc.WaitForExit()
exit $proc.ExitCode
