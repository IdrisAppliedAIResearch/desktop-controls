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
    "$PSScriptRoot\llama-swap.yaml", "$PSScriptRoot\serve-swap.ps1",
    "$PSScriptRoot\..\dsh-phone-proxy.mjs"
)
$open = ''
if ($settings.opencode_password -eq $false) { $open = ' -NoPassword' } else { $files += (Resolve-Path "$PSScriptRoot\..\.opencode-server-password").Path }
& scp.exe @ssh @files "${laptop}:$($there.Replace('\', '/'))/"
if ($LASTEXITCODE) { throw 'The files could not be copied to the laptop.' }
# What each model is started with. If you keep the run configs that Strata has made on the laptop in a folder strata next
# to this script, they are copied back. The profiles that llama-swap.yaml starts name these files.
$launch = @(Get-ChildItem "$PSScriptRoot\strata\*.json" -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
if ($launch) { & scp.exe @ssh @launch "${laptop}:$((Split-Path $there).Replace('\', '/'))/AppData/Local/Strata/launch/" }
if ($launch -and $LASTEXITCODE) { throw "The models' settings could not be copied to the laptop." }
# For the agents' tool restart_service: the program, and the laptop's steps under the name that it looks for.
$folder = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes("[void](New-Item -ItemType Directory -Force '$there\restart')"))
& ssh.exe @ssh $laptop "powershell -NoProfile -NonInteractive -EncodedCommand $folder"
& scp.exe @ssh "$PSScriptRoot\..\restart\restart.mjs" "${laptop}:$($there.Replace('\', '/'))/restart/restart.mjs"
if (-not $LASTEXITCODE) { & scp.exe @ssh "$PSScriptRoot\..\restart\laptop-service.ps1" "${laptop}:$($there.Replace('\', '/'))/restart/service.ps1" }
if ($LASTEXITCODE) { throw 'The program for restarts could not be copied to the laptop.' }
& ssh.exe @ssh $laptop "powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $there\phone-services.ps1 install$open"
if ($LASTEXITCODE) { throw 'The tasks could not be registered on the laptop.' }
