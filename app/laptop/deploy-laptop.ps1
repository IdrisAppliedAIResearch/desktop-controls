# Copies the laptop half of Desktop Controls to the laptop and registers its two on-demand tasks.
# Run on the desktop after changing anything in this folder. Restarts nothing.
$ErrorActionPreference = 'Stop'
$settings = Get-Content "$PSScriptRoot\..\phone-settings.json" -Raw | ConvertFrom-Json
$it = $settings.laptop
$ssh = @('-q', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', '-i', ($it.ssh_key -replace '^~', $env:USERPROFILE).Replace('/', '\'))
$laptop = "$($it.user)@$($it.address)"
$there = "$($it.home)\llm-control"
$files = @(
    "$PSScriptRoot\phone-services.ps1", "$PSScriptRoot\phone-dsh.mjs", "$PSScriptRoot\phone-dsh.patch.yml", "$PSScriptRoot\phone-opencode.json",
    "$PSScriptRoot\..\dsh-phone-proxy.mjs"
)
$open = ''
if ($settings.opencode_password -eq $false) { $open = ' -NoPassword' } else { $files += (Resolve-Path "$PSScriptRoot\..\.opencode-server-password").Path }
& scp.exe @ssh @files "${laptop}:$($there.Replace('\', '/'))/"
if ($LASTEXITCODE) { throw 'The files could not be copied to the laptop.' }
& ssh.exe @ssh $laptop "powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $there\phone-services.ps1 install$open"
if ($LASTEXITCODE) { throw 'The tasks could not be registered on the laptop.' }
