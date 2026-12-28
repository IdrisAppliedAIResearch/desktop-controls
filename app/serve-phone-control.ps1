$ErrorActionPreference = 'Stop'
$settings = Get-Content "$PSScriptRoot\phone-settings.json" -Raw | ConvertFrom-Json
$mutex = New-Object System.Threading.Mutex($false, "Global\$($settings.instance)PhoneControl")
if (-not $mutex.WaitOne(0)) { $mutex.Dispose(); exit 0 }

function Test-ControlHealth {
    try {
        foreach ($path in '/api/status', '/api/schedules') {
            $r = Invoke-WebRequest -Uri ('http://127.0.0.1:4098' + $path) -TimeoutSec 5 -UseBasicParsing
            if ($r.StatusCode -ne 200) { return $false }
            $null = $r.Content | ConvertFrom-Json -ErrorAction Stop
        }
        return $true
    } catch { return $false }
}

try {
    # If the supervisor is taking over an existing Python listener, restart it
    # under this supervisor so the loaded code and health checks stay in sync.
    $existing = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 4098 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    $process = $null
    if ($existing) {
        $owner = Get-Process -Id $existing.OwningProcess -ErrorAction SilentlyContinue
        if ($owner -and $owner.ProcessName -eq 'python') {
            Add-Content -LiteralPath (Join-Path $PSScriptRoot 'logs\phone-control-supervisor.log') -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' restarting existing phone-control listener under the active supervisor')
            Stop-Process -Id $existing.OwningProcess -Force -ErrorAction SilentlyContinue
            $deadline = (Get-Date).AddSeconds(15)
            while ((Get-Date) -lt $deadline -and (Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 4098 -State Listen -ErrorAction SilentlyContinue)) {
                Start-Sleep -Seconds 1
            }
            if (Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 4098 -State Listen -ErrorAction SilentlyContinue) {
                Add-Content -LiteralPath (Join-Path $PSScriptRoot 'logs\phone-control-supervisor.log') -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' could not release port 4098; existing process restart was denied')
                exit 1
            }
        } else {
            exit 1
        }
    }
    $python = "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe"
    New-Item -ItemType Directory -Force (Join-Path $PSScriptRoot 'logs') | Out-Null
    while ($true) {
        # The notifier has its own singleton mutex and survives phone-chat stops.
        if (-not (Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like '*notify-watcher.py*' })) {
            Start-Process -FilePath "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -ArgumentList @('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',(Join-Path $PSScriptRoot 'serve-notify.ps1')) -WindowStyle Hidden | Out-Null
        }
        if (-not $process -or $process.HasExited) {
            $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
            $process = Start-Process -FilePath $python -ArgumentList @('-u', ('"' + (Join-Path $PSScriptRoot 'phone-control.py') + '"')) -WindowStyle Hidden -PassThru `
                -RedirectStandardOutput (Join-Path $PSScriptRoot "logs\phone-control-$stamp.out.log") `
                -RedirectStandardError (Join-Path $PSScriptRoot "logs\phone-control-$stamp.err.log")
        }
        $unhealthyChecks = 0
        while (-not $process.WaitForExit(10000)) {
            if (Test-ControlHealth) { $unhealthyChecks = 0 } else { $unhealthyChecks++ }
            if ($unhealthyChecks -ge 3) {
                Add-Content -LiteralPath (Join-Path $PSScriptRoot 'logs\phone-control-supervisor.log') -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' phone-control failed three health checks; restarting it')
                try { $process.Kill() } catch { }
                try { $process.WaitForExit() } catch { }
                break
            }
        }
        Start-Sleep -Seconds 5
    }
} finally { $mutex.ReleaseMutex(); $mutex.Dispose() }
