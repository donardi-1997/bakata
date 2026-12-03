$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'bqa08-profile-cleanup.ps1')
$root = Join-Path (Join-Path $env:LOCALAPPDATA 'Temp') ("Bakata-BQA08-" + [guid]::NewGuid().ToString('N'))
$profile = Join-Path $root 'profile'
$report = Join-Path $root 'report'
$process = $null
try {
    New-Item -ItemType Directory -Path $profile, $report -Force | Out-Null
    Set-Content -LiteralPath (Join-Path $report 'report.json') -Value '{"status":"BLOCKED"}'
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = (Get-Command node -ErrorAction Stop).Source
    $info.UseShellExecute = $false
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.CreateNoWindow = $true
    $info.ArgumentList.Add((Join-Path $PSScriptRoot 'bqa08-profile-crash-fixture.mjs'))
    $info.ArgumentList.Add($profile)
    $process = [Diagnostics.Process]::Start($info)
    $ready = $process.StandardOutput.ReadLineAsync()
    if (-not $ready.Wait(30000) -or $ready.Result -ne 'BQA08_BROWSER_READY') {
        throw 'Offline Chromium fixture did not become ready.'
    }
    $targets = @(Get-CimInstance Win32_Process | Where-Object {
        $_.Name -like '*chrome*.exe' -and $_.CommandLine -and
        $_.CommandLine.Contains($profile) -and $_.CommandLine.Contains('--user-data-dir=') -and
        -not $_.CommandLine.Contains('--type=')
    })
    if ($targets.Count -ne 1) { throw 'Could not uniquely identify the fixture browser process.' }
    Stop-Process -Id $targets[0].ProcessId -Force -ErrorAction Stop
    if (-not $process.WaitForExit(30000)) { throw 'Fixture process did not detect Chromium termination.' }
    if ($process.ExitCode -ne 2) { throw 'Browser termination did not produce a nonzero blocked fixture outcome.' }
    try { throw 'synthetic browser termination' }
    finally { Remove-Bqa08Profile $root $profile }
}
catch {
    if ($_.Exception.Message -ne 'synthetic browser termination') { throw }
    if (Test-Path -LiteralPath $profile) { throw 'Terminated Chromium profile was not removed.' }
    if (-not (Test-Path -LiteralPath (Join-Path $report 'report.json'))) { throw 'Report was not retained.' }
    Write-Host 'BQA-08 crash cleanup: uniquely identified fixture Chromium terminated; profile removed; report retained.'
}
finally {
    if ($process -and -not $process.HasExited) {
        $process.Kill()
        $process.WaitForExit()
    }
    Remove-Bqa08Profile $root $profile
    if (Test-Path -LiteralPath (Join-Path $report 'report.json')) { Remove-Item -LiteralPath (Join-Path $report 'report.json') -Force }
    if (Test-Path -LiteralPath $report) { Remove-Item -LiteralPath $report -Force }
    if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Force }
}
