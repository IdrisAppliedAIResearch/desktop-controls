# Runs a PowerShell script of this PC on the laptop, over SSH, and shows what it says. For repairing the laptop when its
# agent cannot: its model is gone, or serves something else than the agent expects.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File on-laptop.ps1 fix.ps1 [arguments for it]
#
# A file and not a line of commands, because quotes do not survive the way through SSH. Nothing stays behind there.
# It ends with the script's exit code: 1 if the script failed, 255 if the laptop cannot be reached.
#
# WHATEVER THE SCRIPT STARTS ENDS WITH IT, because Windows closes everything a remote connection has started. That
# is how the laptop's model was gone a second after it had been called healthy. A model or a service goes through what
# is there for it: Desktop Controls (/api/laptop-action), or bin\switch-local-model.ps1 in the laptop's home folder.
# Anything else that has to live on:  Invoke-CimMethod Win32_Process -MethodName Create -Arguments @{CommandLine='...'}
#
# Deletions on the laptop need the human's approval as they do here, so they do not belong in such a script.
param([Parameter(Mandatory, Position = 0)][string]$Script, [Parameter(ValueFromRemainingArguments)][string[]]$Rest)
$ErrorActionPreference = 'Stop'
$it = (Get-Content "$PSScriptRoot\phone-settings.json" -Raw | ConvertFrom-Json).laptop
$laptop = "$($it.user)@$($it.address)"
$ssh = "$env:SystemRoot\System32\OpenSSH"
$options = '-q', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', '-i', ($it.ssh_key -replace '^~', $HOME).Replace('/', '\')
$file = (Resolve-Path -LiteralPath $Script).ProviderPath
$there = "on-laptop-$([guid]::NewGuid().ToString('N')).ps1"      # in the home folder, where scp arrives

# A mark at the beginning tells Windows PowerShell on the other side that this is UTF-8.
$copy = Join-Path ([IO.Path]::GetTempPath()) $there
[IO.File]::WriteAllText($copy, [IO.File]::ReadAllText($file), (New-Object Text.UTF8Encoding $true))
try {
    $ErrorActionPreference = 'Continue'      # a program's words on stderr are not our failure
    & "$ssh\scp.exe" @options $copy "${laptop}:$there"
    if ($LASTEXITCODE -ne 0) { Write-Host 'The laptop cannot be reached. Is it on? Desktop Controls can wake it.'; exit 255 }
    # The arguments travel as Base64, for the same reason as the script. The outer command removes the copy in any case.
    $list = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes((ConvertTo-Json @($Rest | Where-Object { $_ -ne $null }) -Compress)))
    $run = @"
`$ProgressPreference = 'SilentlyContinue'; [Console]::OutputEncoding = [Text.Encoding]::UTF8; `$code = 1
`$with = @([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('$list')) | ConvertFrom-Json | ForEach-Object { `$_ })
try { & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "`$HOME\$there" @with; `$code = `$LASTEXITCODE } finally { [IO.File]::Delete("`$HOME\$there") }
exit `$code
"@
    & "$ssh\ssh.exe" @options -o ServerAliveInterval=5 -o ServerAliveCountMax=6 $laptop "powershell -NoProfile -NonInteractive -EncodedCommand $([Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($run)))"
    exit $LASTEXITCODE
} finally { [IO.File]::Delete($copy) }
