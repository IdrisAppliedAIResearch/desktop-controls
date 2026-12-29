# Has Desktop Controls start a model or DSH, exactly as its buttons do, and waits until it is ready.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File ask-controls.ps1 start muse
#   powershell -NoProfile -ExecutionPolicy Bypass -File ask-controls.ps1 dsh
#   powershell -NoProfile -ExecutionPolicy Bypass -File ask-controls.ps1 status
#
# For agents and their scripts: a model that one of them started by itself could not write to any temp folder and ended at
# once, with "upstream command exited prematurely". Ends with 1 if it is not ready.
# After a restart of the PC, it waits up to five minutes for Desktop Controls itself.
param([ValidateSet('start', 'dsh', 'status')][string]$What = 'status', [string]$Model = 'muse')
$ErrorActionPreference = 'Stop'
$Page = 'http://127.0.0.1:4098'
function Get-State { Invoke-RestMethod "$Page/api/status" -TimeoutSec 15 }
function Wait-Page { for ($end = (Get-Date).AddMinutes(5); ; Start-Sleep 3) { try { return Get-State } catch { if ((Get-Date) -gt $end) { throw } } } }
function Show-Running($state) { if (@($state.running).Count) { ($state.running | ForEach-Object { "$($_.model): $($_.state)" }) -join ', ' } else { 'no model is loaded' } }
try {
    if ($What -eq 'status') { Show-Running (Get-State); exit 0 }
    $state = Wait-Page
    $body = @{ action = $(if ($What -eq 'dsh') { 'dsh_start' } else { 'start' }); model = $Model; request_id = [guid]::NewGuid().ToString(); quiet = $true } | ConvertTo-Json
    $job = Invoke-RestMethod "$Page/api/action" -Method Post -Headers @{ Origin = $Page; 'X-Control-Token' = $state.csrf } -ContentType 'application/json' -Body $body -TimeoutSec 30
    for ($end = (Get-Date).AddMinutes(10); (Get-Date) -lt $end; Start-Sleep 2) {
        $state = Get-State
        if ($state.job.id -eq $job.id -and $state.job.state -notin 'running', 'starting', 'queued') { break }
    }
    "$($state.job.message)$(if ($What -eq 'start') { ' ' + (Show-Running $state) })"
    exit [int]($state.job.state -ne 'done')
} catch {
    $said = $_.ErrorDetails.Message
    "Desktop Controls did not do it: $(if ($said) { $said } else { $_.Exception.Message })"
    exit 1
}
