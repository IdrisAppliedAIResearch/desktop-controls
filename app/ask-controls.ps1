# Has Desktop Controls start a model, exactly as its button does, and waits until it is ready.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File ask-controls.ps1 start muse
#   powershell -NoProfile -ExecutionPolicy Bypass -File ask-controls.ps1 status
#
# For agents and their scripts: a model that one of them started by itself could not write to any temp folder and ended at
# once, with "upstream command exited prematurely". Ends with 1 if the model is not ready.
param([ValidateSet('start', 'status')][string]$What = 'status', [string]$Model = 'muse')
$ErrorActionPreference = 'Stop'
$Page = 'http://127.0.0.1:4098'
function Get-State { Invoke-RestMethod "$Page/api/status" -TimeoutSec 15 }
function Show-Running($state) { if (@($state.running).Count) { ($state.running | ForEach-Object { "$($_.model): $($_.state)" }) -join ', ' } else { 'no model is loaded' } }
try {
    $state = Get-State
    if ($What -eq 'status') { Show-Running $state; exit 0 }
    $body = @{ action = 'start'; model = $Model; request_id = [guid]::NewGuid().ToString(); quiet = $true } | ConvertTo-Json
    $job = Invoke-RestMethod "$Page/api/action" -Method Post -Headers @{ Origin = $Page; 'X-Control-Token' = $state.csrf } -ContentType 'application/json' -Body $body -TimeoutSec 30
    for ($end = (Get-Date).AddMinutes(10); (Get-Date) -lt $end; Start-Sleep 2) {
        $state = Get-State
        if ($state.job.id -eq $job.id -and $state.job.state -notin 'running', 'starting', 'queued') { break }
    }
    "$($state.job.message) $(Show-Running $state)"
    exit [int]($state.job.state -ne 'done')
} catch {
    $said = $_.ErrorDetails.Message
    "Desktop Controls did not do it: $(if ($said) { $said } else { $_.Exception.Message })"
    exit 1
}
