# How each service of this PC is stopped and started for the agents' tool `restart_service` (restart.mjs beside this file).
# On the desktop, Desktop Controls does it, exactly as its buttons do.
#
#   service.ps1 check|stop|start dsh|opencode|model|computer [what check has said]
#   service.ps1 clear computer
#
# check: ends with 0 if it may be restarted now, and its last line names what `stop` and `start` need to know.
#
# computer: only an agent's restart brings DSH back, and that model which was loaded. `stop` leaves a task that runs once, at
# the next start of the PC within an hour, and is gone after that. When the human restarts the PC, there is no such task,
# and nothing starts.
param([Parameter(Mandatory)][ValidateSet('check', 'stop', 'start', 'clear')][string]$Verb,
      [Parameter(Mandatory)][ValidateSet('dsh', 'opencode', 'model', 'computer')][string]$Service, [string]$Detail)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Page = 'http://127.0.0.1:4098'
$Actions = @{ dsh = 'dsh_stop', 'dsh_start', 'STOP DSH'; opencode = 'chat_stop', 'chat_start', 'STOP OPENCODE'; model = 'stop', 'start', 'STOP MODELS' }[$Service]
function Get-State { for ($i = 0; ; $i++) { try { return Invoke-RestMethod "$Page/api/status" -TimeoutSec 15 } catch { if ($i -ge 20) { throw 'Desktop Controls does not answer' }; Start-Sleep 3 } } }
function Stop-With([string]$reason) { $reason; exit 1 }
$Back = "$((Get-Content "$PSScriptRoot\..\phone-settings.json" -Raw | ConvertFrom-Json).instance)-Agent-Goes-On"      # the task that goes on after a restart of the PC
$DryRun = Test-Path "$PSScriptRoot\dry-run"                       # for tests: everything but the restart itself
if ($Verb -eq 'clear') { cmd.exe /d /c 'shutdown /a >nul 2>&1'; Unregister-ScheduledTask -TaskName $Back -Confirm:$false -ErrorAction SilentlyContinue; exit 0 }
if ($Service -eq 'computer' -and $Verb -eq 'stop') {
    try {
        $run = New-ScheduledTaskAction -Execute $env:RESTART_NODE -Argument "`"$PSScriptRoot\restart.mjs`" `"$env:RESTART_JOB`" --after-boot"
        $once = New-ScheduledTaskTrigger -AtStartup
        $once.StartBoundary = (Get-Date).ToString('s'); $once.EndBoundary = (Get-Date).AddHours(1).ToString('s')
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -DeleteExpiredTaskAfter ([TimeSpan]::Zero) -Hidden
        Register-ScheduledTask -TaskName $Back -Action $run -Trigger $once -Settings $settings -Force `
            -Principal (New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\$env:USERNAME" -LogonType S4U -RunLevel Highest) `
            -Description 'An agent restarts this PC. This starts DSH once afterwards, so that it goes on.' | Out-Null
    } catch { Stop-With "The PC was not restarted, because nothing could be left that brings the agent back: $($_.Exception.Message)" }
    if (-not $DryRun) { shutdown.exe /r /t 12 /d p:0:0 /c 'An agent restarts this PC and goes on afterwards.'; if ($LASTEXITCODE) { Unregister-ScheduledTask -TaskName $Back -Confirm:$false; Stop-With "Windows refused the restart ($LASTEXITCODE)." } }
    'The PC restarts.'; exit 0
}
if ($Service -eq 'computer' -and $Verb -eq 'start') {
    # Desktop Controls itself needs a moment after the start of the PC.
    & $PSCommandPath start dsh; $dsh = $LASTEXITCODE
    if ($Detail) { & $PSCommandPath start model $Detail }
    exit $dsh
}
try {
    $state = Get-State
    if ($Verb -eq 'check') {
        if ($state.job.state -in 'running', 'starting', 'queued') { Stop-With "Desktop Controls is busy with something else right now ($($state.job.action)). Try again in a minute." }
        if ($state.schedule_active) { Stop-With 'One of the human''s scheduled tasks is running on this PC. Wait until it is finished.' }
        $soon = (Invoke-RestMethod "$Page/api/schedules" -TimeoutSec 15).tasks | Where-Object { $_.enabled -and $_.next_due -and [Math]::Abs($_.next_due - [DateTimeOffset]::Now.ToUnixTimeSeconds() - 120) -lt 120 }
        if ($soon) { Stop-With "A scheduled task of the human ($(@($soon)[0].title)) starts in a few minutes. Wait until it is finished." }
        if ($Service -eq 'opencode' -and -not $state.chat) { Stop-With 'OpenCode is not running, so there is nothing to restart.' }
        # An agent of OpenCode passes `own:<its session>`, because it is at work itself.
        $busy = @(if ($state.opencode_activity) { $state.opencode_activity.PSObject.Properties | Where-Object { $_.Value -and $_.Value -ne 'idle' -and "own:$($_.Name)" -ne $Detail } })
        if ($Service -eq 'computer') {
            # Somebody who works here must not lose anything. A locked screen counts as nobody.
            if ($Detail -ne 'force' -and (Get-Process explorer -ErrorAction SilentlyContinue) -and -not (Get-Process LogonUI -ErrorAction SilentlyContinue)) {
                Stop-With 'The human is signed in on this PC and the screen is not locked, so unsaved work could be lost. Ask whether it may restart anyway. If they agree, call this again with signed_in_ok.'
            }
        }
        if ($Service -ne 'dsh' -and $busy.Count) { Stop-With 'Another OpenCode chat is at work right now, and the restart would cut it off.' }
        if ($Service -in 'model', 'computer') {
            $names = @{ 'qwen4-35b-a3b' = 'qwen4'; 'deepseek-v4.1-flash-1214' = 'dsv411214'; 'muse-glimmer' = 'muse'; 'mistral-5-nano' = 'mistral' }
            $now = @($state.running)[0].model
            if (-not $now -and $Service -eq 'computer') { exit 0 }
            if (-not $now) { Stop-With 'No model is loaded, so there is none to restart.' }
            if (-not $names[$now]) { Stop-With "Desktop Controls does not know the model $now." }
            $names[$now]
        }
        exit 0
    }
    $body = @{ action = $Actions[[int]($Verb -eq 'start')]; model = $(if ($Detail) { $Detail } else { 'muse' }); request_id = [guid]::NewGuid().ToString(); quiet = $true }
    if ($Verb -eq 'stop') { $body.confirmation = $Actions[2] }
    $job = Invoke-RestMethod "$Page/api/action" -Method Post -Headers @{ Origin = $Page; 'X-Control-Token' = $state.csrf } -ContentType 'application/json' -Body ($body | ConvertTo-Json) -TimeoutSec 30
    do { Start-Sleep -Milliseconds 700; $state = Get-State } while ($state.job.id -eq $job.id -and $state.job.state -in 'running', 'starting', 'queued')
    if ($state.job.id -ne $job.id) { Stop-With 'Desktop Controls was given something else to do meanwhile.' }
    $state.job.message
    exit [int]($state.job.state -ne 'done')
} catch {
    $said = $_.ErrorDetails.Message
    Stop-With "Desktop Controls did not do it: $(if ($said) { $said } else { $_.Exception.Message })"
}
