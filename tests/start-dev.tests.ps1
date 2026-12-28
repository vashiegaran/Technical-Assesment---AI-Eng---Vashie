$ErrorActionPreference = 'Stop'
$global:launcherTestStarts = @()
$global:launcherTestStops = @()

function Test-Path { param($LiteralPath, $PathType) return $true }
function Get-Command { param($Name, $ErrorAction) return @{ Source = 'npm.cmd' } }
function Get-NetTCPConnection { param($LocalPort, $State, $ErrorAction) return $null }
function Start-Process {
    param($FilePath, $ArgumentList, $WorkingDirectory, [switch]$NoNewWindow, [switch]$PassThru)
    $global:launcherTestStarts += [pscustomobject]@{ FilePath = $FilePath; Arguments = $ArgumentList; Directory = $WorkingDirectory }
    $process = [pscustomobject]@{ Id = (4000 + $global:launcherTestStarts.Count); HasExited = ($global:launcherTestStarts.Count -eq 2); ExitCode = 17 }
    $process | Add-Member -MemberType ScriptMethod -Name Refresh -Value { }
    return $process
}
function taskkill.exe { $global:launcherTestStops += $args }

$originalApiUrl = $env:NEXT_PUBLIC_API_URL
try {
    $env:NEXT_PUBLIC_API_URL = 'original-test-value'
    try {
        & (Join-Path (Split-Path $PSScriptRoot -Parent) 'start-dev.ps1') -FrontendPort 3100
        throw 'Expected the simulated frontend exit to stop the launcher.'
    }
    catch {
        if ($_.Exception.Message -notmatch 'Frontend process exited with code 17') { throw }
    }
    if ($global:launcherTestStarts.Count -ne 2) { throw 'Launcher did not start two processes.' }
    if ($global:launcherTestStarts[0].Arguments -notcontains '--env-file') { throw 'API did not receive the .env file.' }
    if (($global:launcherTestStarts[1].Arguments -join ' ') -notmatch 'npm.cmd run dev -- --port 3100') { throw 'Frontend command or port is wrong.' }
    if (($global:launcherTestStops -join ' ') -notmatch '4001') { throw 'The remaining API process was not stopped.' }
    if ($env:NEXT_PUBLIC_API_URL -ne 'original-test-value') { throw 'Frontend environment was not restored.' }
    Write-Output 'Launcher lifecycle test passed.'
}
finally {
    $env:NEXT_PUBLIC_API_URL = $originalApiUrl
}