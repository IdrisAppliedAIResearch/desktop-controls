# The laptop's own DSH and OpenCode pages, started and stopped from Desktop Controls.
# Runs ON THE LAPTOP; the desktop calls it over SSH (phone-laptop.py). Source: llm-control\laptop
# on the desktop, copied here by deploy-laptop.ps1.
#
#   phone-services.ps1 start  dsh|opencode
#   phone-services.ps1 stop   dsh|opencode
#   phone-services.ps1 host   dsh|opencode     what the scheduled tasks run
#   phone-services.ps1 model  muse|qwen4|off   bin\switch-local-model.ps1, with the laptop kept awake
#   phone-services.ps1 sleep
#   phone-services.ps1 install                 registers the two tasks (elevated, once). -NoPassword: OpenCode then lets everyone in
#
# Nothing here starts by itself. The tasks have no trigger, and work with nobody signed in.
# Everything a service starts, its tailnet address included, ends with its task, so a stop or a
# restart of the laptop leaves nothing behind.
param(
    [Parameter(Mandatory = $true, Position = 0)][ValidateSet('start', 'stop', 'host', 'model', 'sleep', 'install')][string]$Action,
    [Parameter(Position = 1)][ValidateSet('dsh', 'opencode', 'muse', 'qwen4', 'off')][string]$Service,
    [switch]$NoPassword                                          # only when the desktop's settings say opencode_password: false
)
$ErrorActionPreference = 'Stop'

$Root = $PSScriptRoot                                            # llm-control in the laptop's home folder
$HomeFolder = Split-Path $Root
$Npm = "$HomeFolder\AppData\Roaming\npm\node_modules"
$Node = 'C:\Program Files\nodejs\node.exe'
$Tailscale = 'C:\Program Files\Tailscale\tailscale.exe'
# Never the home folder: DSH's sandbox lowers the protection of the folder it works in, and of
# everything below it, and leaves it lowered.
$DshFolder = "$HomeFolder\PycharmProjects"
$Services = @{
    dsh      = @{ Name = 'DSH'; Task = 'PhoneDsh'; Port = 3092; Backend = 3091; Https = 8445 }   # Port is the sign-in proxy
    opencode = @{ Name = 'OpenCode'; Task = 'PhoneOpenCode'; Port = 4096; Https = 8443 }
}

function Test-Port([int]$port) {
    [bool](Get-NetTCPConnection -LocalPort $port -LocalAddress 127.0.0.1 -State Listen -ErrorAction SilentlyContinue)
}
function Get-Password { if (Test-Path "$Root\.opencode-server-password") { "$(Get-Content "$Root\.opencode-server-password" -Raw)".Trim() } }
$PasswordMissing = 'OpenCode has no password on the laptop, so it was not started. Run laptop\deploy-laptop.ps1 on the desktop.'
function Stop-WithReason([string]$reason) { [Console]::Error.WriteLine($reason); exit 1 }
function Start-Part([string]$name, [string]$file, [string[]]$arguments, [string]$folder = $HomeFolder) {
    $log = Join-Path $Root "logs\$name"
    Start-Process -FilePath $file -ArgumentList $arguments -WorkingDirectory $folder -NoNewWindow -PassThru `
        -RedirectStandardOutput "$log.out.log" -RedirectStandardError "$log.err.log"
}

if ($Action -eq 'install') {
    $principal = New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\$env:USERNAME" -LogonType S4U -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Hidden `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
    $settings.IdleSettings.StopOnIdleEnd = $false
    foreach ($key in $Services.Keys) {
        $open = if ($NoPassword -and $key -eq 'opencode') { ' -NoPassword' }
        $run = New-ScheduledTaskAction -Execute 'powershell.exe' `
            -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File $Root\phone-services.ps1 host $key$open"
        Register-ScheduledTask -TaskName $Services[$key].Task -Action $run -Principal $principal -Settings $settings `
            -Description "On-demand $($Services[$key].Name) page for Desktop Controls" -Force | Out-Null
        "registered $($Services[$key].Task)"
    }
    exit 0
}

if ($Action -eq 'sleep') {
    # In a process of its own and two seconds later, so that the desktop gets its answer first.
    # Suspend, not hibernate, with wake events left on: a wake packet has to reach it.
    $suspend = 'Start-Sleep 2; Add-Type -AssemblyName System.Windows.Forms; ' +
        '[void][System.Windows.Forms.Application]::SetSuspendState(''Suspend'', $false, $false)'
    $made = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine = 'powershell.exe -NoProfile -NonInteractive -EncodedCommand ' +
            [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($suspend)) }
    if ($made.ReturnValue) { Stop-WithReason "the sleep request could not be started (error $($made.ReturnValue))." }
    'accepted'; exit 0
}

if ($Action -eq 'model') {
    if ($Service -notin 'muse', 'qwen4', 'off') { Stop-WithReason 'Say which model: muse, qwen4 or off.' }
    . "$HomeFolder\bin\stay-awake.ps1"
    $ErrorActionPreference = 'Continue'                          # as that script expects
    & "$HomeFolder\bin\switch-local-model.ps1" $Service
    exit $LASTEXITCODE
}

$it = $Services[$Service]
if (-not $it) { Stop-WithReason 'Say which service: dsh or opencode.' }

if ($Action -eq 'start') {
    if ((Get-ScheduledTask -TaskName $it.Task).State -eq 'Running' -and (Test-Port $it.Port)) { 'already running'; exit 0 }
    if (Test-Port $it.Port) { Stop-WithReason "Port $($it.Port) on the laptop belongs to another program. It was left running." }
    if ($Service -eq 'opencode' -and (Get-ScheduledTask -TaskName $it.Task).Actions[0].Arguments -notmatch ' -NoPassword$' -and -not (Get-Password)) { Stop-WithReason $PasswordMissing }
    Start-ScheduledTask -TaskName $it.Task
    for ($i = 0; $i -lt 120; $i++) {
        Start-Sleep -Milliseconds 500
        if (Test-Port $it.Port) { 'started'; exit 0 }
        if ($i -gt 6 -and (Get-ScheduledTask -TaskName $it.Task).State -ne 'Running') { break }
    }
    Stop-ScheduledTask -TaskName $it.Task -ErrorAction SilentlyContinue
    Stop-WithReason "$($it.Name) did not start on the laptop. See the newest files in $Root\logs there."
}

if ($Action -eq 'stop') {
    # DSH removes its temporary folders only when it may end by itself.
    $server = if ($it.Backend) { Get-NetTCPConnection -LocalPort $it.Backend -LocalAddress 127.0.0.1 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1 }
    if ($server) { Start-Process $Node -ArgumentList "$HomeFolder\bin\stop-node.mjs", $server.OwningProcess, 8 -Wait -WindowStyle Hidden }
    Stop-ScheduledTask -TaskName $it.Task -ErrorAction SilentlyContinue
    # Ending the task ends its launcher; the launcher's job then takes everything it started with it.
    Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
        Where-Object { $_.CommandLine -match "phone-services\.ps1`"?\s+host\s+$Service" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    for ($i = 0; $i -lt 30; $i++) {
        if (-not (Test-Port $it.Port)) { 'stopped'; exit 0 }
        Start-Sleep -Milliseconds 500
    }
    Stop-WithReason "Port $($it.Port) on the laptop is still in use after stopping $($it.Name)."
}

# host: started by the scheduled task, and runs as long as the service does.
. "$HomeFolder\bin\full-speed.ps1"
. "$HomeFolder\bin\stay-awake.ps1"
# The same job also ends everything in it when this launcher ends, however it ends.
$ending = New-Object byte[] 144                                  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
$limits.CopyTo($ending, 0)
[BitConverter]::GetBytes([uint32](0x20 -bor 0x2000)).CopyTo($ending, 16)   # priority class, kill on close
if (-not [Native.Job]::SetInformationJobObject($job, 9, $ending, 144)) { Stop-WithReason 'Cannot tie the service to its task.' }

function Start-Address {
    # In the foreground on purpose: this address exists only while this program runs. Tailnet only.
    Start-Part "phone-$Service-address" $Tailscale @('serve', "--https=$($it.Https)", "http://127.0.0.1:$($it.Port)")
}
New-Item -ItemType Directory -Force (Join-Path $Root 'logs') | Out-Null
# A new chat uses the model that is loaded, Muse Glimmer when none is.
$model = if (Test-Port 8080) { 'qwen4' } else { 'muse' }
if ($Service -eq 'dsh') {
    $env:PHONE_LAPTOP_MODEL = $model
    $bin = "$Root\phone-dsh.mjs"
    # The proxy looks for DSH's launch token in logs named dsh-web-*.out.log.
    $dsh = Start-Part 'dsh-web-phone' $Node @($bin, 'web', '--no-open', '--port', $it.Backend) $DshFolder
    for ($i = 0; $i -lt 150 -and -not (Test-Port $it.Backend); $i++) {
        if ($dsh.HasExited) { Stop-WithReason 'DSH ended while starting.' }
        Start-Sleep -Milliseconds 300
    }
    # As on the desktop, the proxy keeps DSH's sign-in to itself and restarts DSH if it dies.
    # A restarted DSH writes its new token to the proxy's own log.
    $main = Start-Part 'phone-dsh-proxy' $Node @("$Root\dsh-phone-proxy.mjs", $it.Port, '127.0.0.1', $it.Backend,
        "$Root\logs\phone-dsh-proxy.out.log", $bin, $DshFolder, '--trusted-host',
        (& $Tailscale status --json | Out-String | ConvertFrom-Json).Self.DNSName.TrimEnd('.')) $DshFolder
} else {
    $env:OPENCODE_CONFIG = "$Root\phone-opencode.json"           # adds the laptop's models to the user's own settings
    if ($model -eq 'qwen4') { $env:OPENCODE_CONFIG_CONTENT = '{"model":"local-qwen4/qwen4-35b-a3b-ud-q4-k-xl"}' }
    $env:OPENCODE_ENABLE_EXA = '1'
    $env:PLAYWRIGHT_BROWSERS_PATH = 'C:\agent-tools\browsers'   # for its browser tools; it also starts with nobody signed in
    # It asks for the password that deploy-laptop.ps1 has put next to this script, and does not start without one.
    Remove-Item Env:OPENCODE_SERVER_PASSWORD, Env:OPENCODE_SERVER_USERNAME -ErrorAction SilentlyContinue
    if (-not $NoPassword) {
        $env:OPENCODE_SERVER_PASSWORD = Get-Password
        if (-not $env:OPENCODE_SERVER_PASSWORD) { Stop-WithReason $PasswordMissing }
    }
    $main = Start-Part 'phone-opencode' (Join-Path $Npm 'opencode-ai\bin\opencode.exe') @(
        'serve', '--port', $it.Port, '--hostname', '127.0.0.1', '--print-logs', '--log-level', 'INFO')
}
$address = Start-Address
while (-not $main.HasExited) {
    Start-Sleep -Seconds 3
    if ($address.HasExited) { $address = Start-Address }         # Tailscale itself was restarted
}
exit 1
