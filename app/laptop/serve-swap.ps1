# Runs llama-swap on this laptop: all its models behind http://127.0.0.1:8000/v1, one loaded at a time.
# Started by bin\switch-local-model.ps1, through WMI, so that it belongs neither to the remote connection nor to the
# agent's shell that asked for it. Source: llm-control\laptop on the desktop, copied here by deploy-laptop.ps1.
#
# It loads nothing by itself: a request loads the model that it names. While DSH or OpenCode runs, this stays without a
# model as well, so that choosing a model there is enough. A minute after the last of them has ended, and with no model
# loaded, it ends too. When this ends, however it ends, the model ends with it.
#
# As every launcher here: full speed for programs without a window (part of Qwen4 computes on the processor). The laptop
# is kept from falling asleep on its own only while a model is loaded.
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot                                            # llm-control in the laptop's home folder
$tools = "$(Split-Path $root)\bin"
$swap = 'http://127.0.0.1:8000'
$only = New-Object Threading.Mutex($false, 'Global\LaptopLlamaSwap')
try { if (-not $only.WaitOne(3000)) { exit } } catch [Threading.AbandonedMutexException] { }   # there is one already; or the last one was killed
$paused = "$root\logs\llama-swap.paused"                         # see Stop-Model in switch-local-model.ps1
. "$tools\full-speed.ps1"
$ending = New-Object byte[] 144                                  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
$limits.CopyTo($ending, 0)
[BitConverter]::GetBytes([uint32](0x20 -bor 0x2000)).CopyTo($ending, 16)   # priority class, kill on close
if (-not [Native.Job]::SetInformationJobObject($job, 9, $ending, 144)) { throw 'Cannot tie the models to this launcher.' }

$exe = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\mostlygeek.llama-swap*\llama-swap.exe" | Select-Object -First 1
if (-not $exe) { throw 'llama-swap is not installed: winget install mostlygeek.llama-swap' }
$config = "$root\llama-swap.yaml"
$log = "$root\logs\llama-swap"                                   # what the models say is in there too; the last run is kept
function Get-Config { try { (Get-FileHash $config -Algorithm SHA256).Hash } catch { $script:read } }     # being replaced right now: as before
function Resume-Swap {
    try { $null = Invoke-RestMethod "$swap/api/models/resume" -Method Post -TimeoutSec 5; Remove-Item $paused -ErrorAction SilentlyContinue } catch { }
}
function Start-Swap {
    Move-Item "$log.log" "$log.before.log" -Force -ErrorAction SilentlyContinue
    $script:read = Get-Config
    Set-Content "$log.settings" $read -ErrorAction SilentlyContinue   # "off" waits for this after a change
    $script:run = Start-Process $exe.FullName -ArgumentList '-config', "`"$config`"", '-listen', '127.0.0.1:8000' `
        -NoNewWindow -PassThru -RedirectStandardOutput "$log.log" -RedirectStandardError "$log.err.log"
    $script:since = Get-Date
    for ($i = 0; $i -lt 40 -and -not $run.HasExited; $i++) {     # and without a pause from before
        try { $null = Invoke-RestMethod "$swap/running" -TimeoutSec 2; Resume-Swap; break } catch { Start-Sleep -Milliseconds 250 }
    }
}
function Stop-Rest {
    # llama-swap has ended without its model, which then still holds the GPU and its port.
    Get-CimInstance Win32_Process -Filter "ParentProcessId=$($run.Id)" | Where-Object { $_.CreationDate -ge $since.AddSeconds(-5) } |
        ForEach-Object { taskkill.exe /PID $_.ProcessId /T /F 2>&1 | Out-Null }
}
function Test-Harness {
    # DSH, its sign-in proxy, OpenCode. Or one of them that is only just starting.
    $open = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() | ForEach-Object { $_.Port }
    if ($open | Where-Object { $_ -in 3091, 3092, 4096 }) { return $true }
    [bool](Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" | Where-Object { $_.CommandLine -match 'phone-services\.ps1"?\s+host\s' })
}

Start-Swap
$awake = $null
$alone = $null
$ends = @()
while ($true) {
    if ($run.HasExited) {
        # It has died, because "off" ends this launcher or only unloads the model. It comes back three times in ten
        # minutes at most, and only if somebody needs it. An agent that was waiting asks again by itself.
        $ends = @($ends | Where-Object { ((Get-Date) - $_).TotalMinutes -lt 10 }) + (Get-Date)
        $ErrorActionPreference = 'Continue'; Stop-Rest; $ErrorActionPreference = 'Stop'
        if ($ends.Count -gt 3 -or -not ($loaded -or (Test-Harness))) { break }
        Start-Sleep -Seconds 2
        Start-Swap
        $loaded = $false
        continue
    }
    try { $loaded = @((Invoke-RestMethod "$swap/running" -TimeoutSec 5).running).Count -gt 0 } catch { }   # no answer: as before
    # A trouble with one of these must not end the model.
    try {
        if ($loaded -and (-not $awake -or $awake.HasExited)) {
            $awake = Start-Process powershell.exe -PassThru -WindowStyle Hidden -ArgumentList '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                '-Command', "`". '$tools\stay-awake.ps1'; while (`$true) { Start-Sleep 3600 }`""
        } elseif (-not $loaded -and $awake) {
            Stop-Process -Id $awake.Id -Force -ErrorAction SilentlyContinue
            $awake = $null
        }
        # Longer than an agent goes on trying (retryPolicy in phone-dsh.patch.yml: a little over three minutes).
        if ((Test-Path $paused) -and ((Get-Date) - (Get-Item $paused).LastWriteTime).TotalSeconds -gt 240) { Resume-Swap }
        # New settings are read while no model is loaded. llama-swap's own -watch-config would unload it, even for the same text with a new date.
        if (-not $loaded -and (Get-Config) -ne $read) { Stop-Process -Id $run.Id -Force; $run.WaitForExit(); Start-Swap; continue }
    } catch { Write-Warning "$_" }
    if ($loaded -or (Test-Harness)) { $alone = $null }
    elseif (-not $alone) { $alone = Get-Date }
    elseif (((Get-Date) - $alone).TotalSeconds -gt 60) { break }
    Start-Sleep -Seconds 5
}
