# How each service of the laptop is stopped and started for the agents' tool `restart_service` (restart.mjs beside this file).
# There it is called service.ps1, in llm-control\restart, where deploy-laptop.ps1 puts it. It does what the phone page's buttons do on the laptop.
#
#   service.ps1 check|stop|start dsh|opencode|model [what check has said]
#
# check: ends with 0 if it may be restarted now, and its last line names what `stop` and `start` need to know: for DSH
# "chat" if a chat had started it, for the model its name.
param([Parameter(Mandatory)][ValidateSet('check', 'stop', 'start')][string]$Verb,
      [Parameter(Mandatory)][ValidateSet('dsh', 'opencode', 'model')][string]$Service, [string]$Detail)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Root = Split-Path $PSScriptRoot
$Services = "$Root\phone-services.ps1"
$StartedByChat = "$Root\started-by-chat"      # such a DSH ends by itself after half an hour without work
function Stop-With([string]$reason) { $reason; exit 1 }
$SignIn = @{}                                                    # OpenCode's password, if it has one
if (Test-Path "$Root\.opencode-server-password") { $SignIn.Authorization = 'Basic ' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('opencode:' + "$(Get-Content "$Root\.opencode-server-password" -Raw)".Trim())) }
function Get-Answer([string]$address) { try { Invoke-RestMethod $address -Headers $SignIn -TimeoutSec 5 } catch { $null } }
function Test-Port([int]$port) { [bool](Get-NetTCPConnection -LocalPort $port -LocalAddress 127.0.0.1 -State Listen -ErrorAction SilentlyContinue) }
try {
    if ($Verb -eq 'check') {
        # An agent of OpenCode passes `own:<its session>`, because it is at work itself.
        $chats = if (Test-Port 4096) { Get-Answer 'http://127.0.0.1:4096/session/status' }
        $busy = @(if ($chats) { $chats.PSObject.Properties | Where-Object { $_.Value.type -and $_.Value.type -ne 'idle' -and "own:$($_.Name)" -ne $Detail } })
        if ($Service -ne 'dsh' -and $busy.Count) { Stop-With 'Another OpenCode chat is at work right now, and the restart would cut it off.' }
        if ($Service -eq 'opencode' -and -not (Test-Port 4096)) { Stop-With 'OpenCode is not running, so there is nothing to restart.' }
        if ($Service -eq 'dsh' -and (Test-Path $StartedByChat)) { 'chat' }
        if ($Service -eq 'model') {
            $names = @{ 'glimmer-gsq-rco-iq3_xxs' = 'muse'; 'qwen4-35b-a3b-ud-q4_k_xl' = 'qwen4' }
            $now = @((Get-Answer 'http://127.0.0.1:8000/running').running)[0]
            if (-not $now) { Stop-With 'No model is loaded, so there is none to restart.' }
            if ($now.state -eq 'starting') { Stop-With 'The model is being loaded right now. Try again in a minute.' }
            if (-not $names[$now.model]) { Stop-With "The laptop does not know the model $($now.model)." }
            $names[$now.model]
        }
        exit 0
    }
    $name = @{ dsh = 'DSH'; opencode = 'OpenCode'; model = 'The model' }[$Service]
    if ($Service -eq 'model') { $wanted = if ($Verb -eq 'stop') { 'off' } elseif ($Detail -in 'muse', 'qwen4') { $Detail } else { 'muse' }; & $Services model $wanted | Out-Null }
    elseif ($Service -eq 'dsh' -and $Verb -eq 'start' -and $Detail -eq 'chat') { & $Services start dsh -ForChat | Out-Null }
    else { & $Services $Verb $Service | Out-Null }
    if ($LASTEXITCODE) { exit 1 }                                 # it has said why
    "$name $(if ($Verb -eq 'stop') { 'has stopped.' } else { 'is ready.' })"
    exit 0
} catch { Stop-With "The laptop did not do it: $($_.Exception.Message)" }
