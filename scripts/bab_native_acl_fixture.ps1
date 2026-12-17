# Synthetic NTFS fixture only; never accepts an operational root.
$ErrorActionPreference = 'Stop'
$probe = Join-Path $PSScriptRoot 'bab_native_acl_probe.ps1'
$shell = Join-Path $PSHOME 'powershell.exe'
$base = Join-Path $HOME ('bab-acl-fixture-' + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $base
$checkout = Join-Path $base 'checkout'
$root = Join-Path $base 'bus'
$external = Join-Path $base 'external'
$manifest = Join-Path $base 'trust.json'
$exe = Join-Path $base 'python.exe'
$junction = Join-Path $base 'junction'
$null = New-Item -ItemType Directory -Path (Join-Path $checkout 'scripts'),$root,$external
$files = @($manifest,$exe,(Join-Path $external 'sentinel'))
foreach ($name in @('bab_native_writer.py','bab.py','bbr_fs.py')) {
    $files += Join-Path (Join-Path $checkout 'scripts') $name
}
foreach ($file in $files) { [IO.File]::WriteAllText($file,'synthetic fixture') }
$before = @{}
foreach ($file in $files) { $before[$file] = (Get-FileHash -LiteralPath $file).Hash }
function Invoke-Check([string]$Label,[string]$Bus,[bool]$Expected) {
    $raw = & $shell -NoProfile -NonInteractive -File $probe -Manifest $manifest -Interpreter $exe -Checkout $checkout -Root $Bus
    $code = $LASTEXITCODE
    $report = $raw | ConvertFrom-Json
    if ($Expected) {
        if ($code -ne 0 -or $report.status -ne 'acl-preflight-pass' -or @($report.findings).Count -ne 0) { throw "FAIL $Label : $raw" }
    } else {
        if ($code -ne 2 -or $report.status -ne 'blocked' -or @($report.findings).Count -lt 1) { throw "FAIL $Label : $raw" }
    }
    Write-Host "PASS $Label"
}
try {
    Invoke-Check 'baseline' $root $true
    $sid = [System.Security.Principal.SecurityIdentifier]::new('S-1-5-11')
    foreach ($right in @('Modify','Delete')) {
        $original = Get-Acl -LiteralPath $manifest
        try {
            $acl = Get-Acl -LiteralPath $manifest
            $rule = [System.Security.AccessControl.FileSystemAccessRule]::new($sid,[System.Security.AccessControl.FileSystemRights]$right,'Allow')
            $acl.AddAccessRule($rule)
            Set-Acl -LiteralPath $manifest -AclObject $acl
            Invoke-Check "untrusted-$right" $root $false
        } finally {
            Set-Acl -LiteralPath $manifest -AclObject $original
        }
        Invoke-Check "restored-$right" $root $true
    }
    $null = New-Item -ItemType Junction -Path $junction -Target $external
    Invoke-Check 'junction' $junction $false
    foreach ($file in $files) {
        if ((Get-FileHash -LiteralPath $file).Hash -ne $before[$file]) { throw 'Fixture content changed' }
    }
    Write-Host 'PASS content-integrity'
    Write-Host 'ACL FIXTURE: 7/7 PASS'
} finally {
    # Remove the junction itself, never traverse its target.
    if (Test-Path -LiteralPath $junction) { [IO.Directory]::Delete($junction) }
    Write-Host "Synthetic evidence retained: $base"
}
