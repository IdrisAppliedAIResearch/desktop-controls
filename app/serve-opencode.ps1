# Runs the OpenCode HTTP server without opening a browser on the desktop.
# The same web UI remains available on port 4096 to the phone and explicit links.
# Registered as scheduled task "LocalLLM-OpenCodeWeb" (at logon).
# Bound to 127.0.0.1 only; reachable from the tailnet via `tailscale serve --http=4096`.
# It asks for the password in .opencode-server-password, unless opencode_password is false in the
# settings. Then everyone who reaches it can run commands here: see the README, Security.

param([switch]$SkipModelWait)
$ErrorActionPreference = "Stop"

# Desktop controls, scheduled tasks and the legacy CLI share one web service.
$settings = Get-Content "$PSScriptRoot\phone-settings.json" -Raw | ConvertFrom-Json
$webMutex = New-Object System.Threading.Mutex($false, "Local\$($settings.instance)OpenCodeWeb")
try { $webOwner = $webMutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $webOwner = $true }
if (-not $webOwner) { $webMutex.Dispose(); exit 0 }
if (Get-NetTCPConnection -LocalPort 4096 -LocalAddress 127.0.0.1 -State Listen -ErrorAction SilentlyContinue) { exit 0 }

# Expose native websearch to local/custom model providers.
$env:OPENCODE_ENABLE_EXA = "1"

# Pre-approve the whole OS temp area for prompt-free single-target scratch
# deletions (removal-approvals.js OPENCODE_SCRATCH_ROOTS, ';'-separated), so
# DSH subagent scratch (Temp\dsh-*) and other temp files never stall a
# scheduled run waiting for a human. The OS temp dir is disposable by design;
# the approval gate still covers everything outside it.
$env:OPENCODE_SCRATCH_ROOTS = "$env:LOCALAPPDATA\Temp"

Set-Location $env:USERPROFILE

$logDir = "$PSScriptRoot\logs"
if (!(Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"

# Only the settings decide about the password, not a variable that is set for the user.
Remove-Item Env:OPENCODE_SERVER_PASSWORD, Env:OPENCODE_SERVER_USERNAME -ErrorAction SilentlyContinue
if ($settings.opencode_password -ne $false) {
    $env:OPENCODE_SERVER_PASSWORD = (Get-Content "$PSScriptRoot\.opencode-server-password" -Raw).Trim()
    if (-not $env:OPENCODE_SERVER_PASSWORD) { throw 'Put a password into .opencode-server-password, or set opencode_password to false.' }
}

# Wait for the model server before accepting sessions, so the phone never opens
# onto a provider that returns connection-refused.
$deadline = (Get-Date).AddMinutes(10)
while (-not $SkipModelWait -and (Get-Date) -lt $deadline) {
    $up = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
    if ($up) { break }
    Start-Sleep -Seconds 5
}

# Redirect at the process level, not with PowerShell operators: in PS 5.1 a native
# exe's stderr routed through `*>&1` is wrapped as NativeCommandError and killed by
# ErrorActionPreference=Stop. opencode writes all of its logs to stderr.
$proc = Start-Process `
    -FilePath "$env:APPDATA\npm\node_modules\opencode-ai\bin\opencode.exe" `
    -ArgumentList "serve","--port","4096","--hostname","127.0.0.1","--print-logs","--log-level","INFO" `
    -WorkingDirectory $env:USERPROFILE `
    -RedirectStandardOutput "$logDir\opencode-web-$stamp.out.log" `
    -RedirectStandardError  "$logDir\opencode-web-$stamp.err.log" `
    -WindowStyle Hidden -PassThru

$proc.WaitForExit()
exit $proc.ExitCode
