# Ensures the DSH phone proxy (127.0.0.1:8445, the token-free phone URL) is running.
# Desktop Controls launches it from the DSH start action; the named mutex and the
# loopback port check make repeat launches no-ops. Tailscale serve maps the phone
# port 8445 to this loopback listener, so the guard must filter 127.0.0.1:
# tailscaled itself listens on 8445 on the tailnet IP and must not fool the check.
#
# The proxy's own log is the dsh web token log: when the proxy self-heals a dead
# backend, the relaunched server's token line lands in the same file the proxy
# re-reads for its cookie exchange (dsh-phone-proxy.mjs design).

$ErrorActionPreference = "Stop"

$settings = Get-Content "$PSScriptRoot\phone-settings.json" -Raw | ConvertFrom-Json
$proxyMutex = New-Object System.Threading.Mutex($false, "Local\$($settings.instance)DshPhoneProxy")
try { $owner = $proxyMutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $owner = $true }
if (-not $owner) { $proxyMutex.Dispose(); exit 0 }
if (Get-NetTCPConnection -LocalPort 8445 -State Listen -LocalAddress '127.0.0.1' -ErrorAction SilentlyContinue) { exit 0 }

$Root = $PSScriptRoot
$Node = "C:\Program Files\nodejs\node.exe"
$DshBin = "$env:APPDATA\npm\node_modules\@deepseek-ai\dsh\lib\bin.js"
$TokenLog = "$env:LOCALAPPDATA\Temp\opencode\dsh-web-tailnet.log"
New-Item -ItemType Directory -Force (Split-Path $TokenLog) | Out-Null

# Detached: the proxy outlives this launcher and the control server. webFlags are
# forwarded to relaunchBackend so a self-healed backend matches serve-dsh-web.ps1.
& $Node (Join-Path $Root 'start-detached.mjs') $TokenLog $Root $Node (Join-Path $Root 'dsh-phone-proxy.mjs') `
    8445 127.0.0.1 3081 $TokenLog $DshBin $env:USERPROFILE `
    --public-url "http://$($settings.desktop.address):3081/" --trusted-host $settings.desktop.address --trusted-host $settings.desktop.name --trusted-host $settings.desktop.host

# Exit; the caller (phone-control start_dsh) waits for the 8445 listener.
