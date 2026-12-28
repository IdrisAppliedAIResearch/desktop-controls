# Gives the laptop the Exa key of this desktop, for the web search that both share (llm-control\research). Once, and
# again after setup-exa.ps1. Windows ties the encrypted file to one machine, so copying it would not work: this opens
# it here, hands the key over inside the SSH connection, and the laptop encrypts it for itself. It is never shown, and
# never written in readable form.
$ErrorActionPreference = 'Stop'
$it = (Get-Content "$PSScriptRoot\..\phone-settings.json" -Raw | ConvertFrom-Json).laptop
$ssh = @('-q', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', '-i', ($it.ssh_key -replace '^~', $env:USERPROFILE).Replace('/', '\'), "$($it.user)@$($it.address)")
Add-Type -AssemblyName System.Security
$key = [Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes("$PSScriptRoot\..\research\exa-key.dpapi"), $null, 'LocalMachine')
$there = {
    $ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
    Add-Type -AssemblyName System.Security
    $key = [Convert]::FromBase64String([Console]::In.ReadToEnd().Trim())
    if ($key.Length -lt 10) { throw 'no key arrived' }
    $file = "$env:USERPROFILE\llm-control\research\exa-key.dpapi"
    [IO.File]::WriteAllBytes($file, [Security.Cryptography.ProtectedData]::Protect($key, $null, 'LocalMachine'))
    [Array]::Clear($key, 0, $key.Length)
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $rights = New-Object Security.AccessControl.FileSecurity
    $rights.SetAccessRuleProtection($true, $false)
    foreach ($who in $me, 'SYSTEM') { $rights.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($who, 'FullControl', 'Allow'))) }
    Set-Acl -LiteralPath $file -AclObject $rights
    'The laptop has the key, encrypted for itself.'
}
$command = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes("$there"))
[Convert]::ToBase64String($key) | ssh.exe @ssh powershell -NoProfile -NonInteractive -EncodedCommand $command
[Array]::Clear($key, 0, $key.Length)
exit $LASTEXITCODE
