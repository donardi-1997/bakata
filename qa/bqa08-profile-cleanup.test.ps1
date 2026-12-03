$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'bqa08-profile-cleanup.ps1')
$root = Join-Path (Join-Path $env:LOCALAPPDATA 'Temp') ("Bakata-BQA08-" + [guid]::NewGuid().ToString('N'))
$profile = Join-Path $root 'profile'
$report = Join-Path $root 'report'
try {
    New-Item -ItemType Directory -Path $profile, $report -Force | Out-Null
    & node (Join-Path $PSScriptRoot 'bqa08-profile-fixture.mjs') $profile
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the offline Chromium fixture profile.' }
    if (-not (Test-Path -LiteralPath (Join-Path $profile 'Default/Network/Cookies'))) { throw 'Chromium profile was not created.' }
    Set-Content -LiteralPath (Join-Path $report 'report.json') -Value '{"status":"BLOCKED"}'
    try {
        Remove-Bqa08Profile $root $report
        throw 'Unexpected path was accepted.'
    } catch {
        if ($_.Exception.Message -notmatch 'Refusing to remove') { throw }
    }
    try {
        try { throw 'synthetic interruption' }
        finally { Remove-Bqa08Profile $root $profile }
    } catch {
        if ($_.Exception.Message -ne 'synthetic interruption') { throw }
    }
    if (Test-Path -LiteralPath $profile) { throw 'Profile was not removed.' }
    if (-not (Test-Path -LiteralPath (Join-Path $report 'report.json'))) { throw 'Report was not retained.' }
    Write-Host 'BQA-08 cleanup: interrupted Chromium profile removed; report retained; unexpected path rejected.'
}
finally {
    Remove-Bqa08Profile $root $profile
    if (Test-Path -LiteralPath (Join-Path $report 'report.json')) { Remove-Item -LiteralPath (Join-Path $report 'report.json') -Force }
    if (Test-Path -LiteralPath $report) { Remove-Item -LiteralPath $report -Force }
    if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Force }
}
