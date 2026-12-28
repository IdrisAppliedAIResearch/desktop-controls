# Runs the DeepSeek Harness web server (port 3081) without opening a desktop browser.
# The phone reaches it through Tailscale serve mappings (8445 = dsh-phone-proxy with
# cookie injection; 8444 = direct). The launch token printed to the log gates cookie
# exchanges (per-process, as designed); dsh-phone-proxy.mjs re-reads the LAST token line
# of its token log, so this launcher appends its token line there too.
# Desktop Controls launches this for the DSH card; the named mutex prevents a second
# supervisor from starting a duplicate server.

$ErrorActionPreference = "Stop"

$settings = Get-Content "$PSScriptRoot\phone-settings.json" -Raw | ConvertFrom-Json
$webMutex = New-Object System.Threading.Mutex($false, "Local\$($settings.instance)DshWeb")
try { $webOwner = $webMutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $webOwner = $true }
if (-not $webOwner) { $webMutex.Dispose(); exit 0 }
if (Get-NetTCPConnection -LocalPort 3081 -State Listen -ErrorAction SilentlyContinue) { exit 0 }

$DshBin = "$env:APPDATA\npm\node_modules\@deepseek-ai\dsh\lib\bin.js"
$Node = "C:\Program Files\nodejs\node.exe"

$logDir = "$PSScriptRoot\logs"
if (!(Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
# dsh-phone-proxy.mjs re-exchanges its session cookie using the LAST token line of
# this file, so every launched server must leave its token line there too.
$TokenLog = "$env:LOCALAPPDATA\Temp\opencode\dsh-web-tailnet.log"

# DSH prints its launch token to stdout; keep it in the out log for the cookie exchange.
# Redirect at the process level (see serve-opencode.ps1 for why PS operators are avoided).
$proc = Start-Process `
    -FilePath $Node `
    -ArgumentList "`"$DshBin`"","web","--no-open","--port","3081","--public-url","http://$($settings.desktop.address):3081/","--trusted-host",$settings.desktop.address,"--trusted-host",$settings.desktop.name,"--trusted-host",$settings.desktop.host `
    -WorkingDirectory $env:USERPROFILE `
    -RedirectStandardOutput "$logDir\dsh-web-$stamp.out.log" `
    -RedirectStandardError  "$logDir\dsh-web-$stamp.err.log" `
    -WindowStyle Hidden -PassThru

# Publish the token line to the proxy's token log while the server is alive, so
# the proxy can re-exchange its session cookie on demand (401 / 6h refresh).
# Redirected stdout can lag the port coming up, so poll until the token line is
# actually flushed to the out log. A one-shot read raced that flush and could
# leave the shared log stale (the phone URL then 502s until a manual refresh).
$deadline = (Get-Date).AddSeconds(90)
$tokenLine = $null
while ((Get-Date) -lt $deadline) {
    if ($proc.HasExited) { break }
    if (Get-NetTCPConnection -LocalPort 3081 -State Listen -ErrorAction SilentlyContinue) {
        $tokenLine = Select-String -Path "$logDir\dsh-web-$stamp.out.log" -Pattern 'token=' -ErrorAction SilentlyContinue | Select-Object -Last 1
        if ($tokenLine) { break }
    }
    Start-Sleep -Milliseconds 500
}
if ($tokenLine) {
    Add-Content -Path $TokenLog -Value $tokenLine.Line
}

$proc.WaitForExit()
exit $proc.ExitCode
