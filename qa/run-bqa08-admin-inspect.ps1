param()
$ErrorActionPreference = 'Stop'
if ($env:BAKATA_QA_LIVE -cne 'YES_QA_ONLY') {
    throw 'BQA-08 requires BAKATA_QA_LIVE=YES_QA_ONLY before any live execution.'
}
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

$runner = Join-Path $PSScriptRoot 'bqa08-admin-inspect.mjs'
if (-not (Test-Path (Join-Path $PSScriptRoot 'node_modules/playwright/package.json'))) {
    throw 'Run npm ci in qa/ before the BQA-08 local browser acceptance.'
}

$runRoot = Join-Path (Join-Path $env:LOCALAPPDATA 'Temp') ("Bakata-BQA08-" + [guid]::NewGuid().ToString('N'))
$profileDirectory = Join-Path $runRoot 'profile'
$reportDirectory = Join-Path $runRoot 'report'
$secure = $null
$plain = $null
$pointer = [IntPtr]::Zero

function Protect-LocalDirectory([string]$Path) {
    New-Item -ItemType Directory -Path $Path -Force | Out-Null
    $acl = Get-Acl -LiteralPath $Path
    $acl.SetAccessRuleProtection($true, $false)
    $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
    $rule = [System.Security.AccessControl.FileSystemAccessRule]::new(
        $sid,
        [System.Security.AccessControl.FileSystemRights]::FullControl,
        [System.Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [System.Security.AccessControl.InheritanceFlags]::ObjectInherit,
        [System.Security.AccessControl.PropagationFlags]::None,
        [System.Security.AccessControl.AccessControlType]::Allow
    )
    $acl.SetAccessRule($rule)
    Set-Acl -LiteralPath $Path -AclObject $acl
}

try {
    Protect-LocalDirectory $runRoot
    Protect-LocalDirectory $profileDirectory
    Protect-LocalDirectory $reportDirectory

    Write-Host 'Enter the QA HTTP Basic Auth password for this local run (hidden input).'
    $secure = Read-Host 'QA HTTP Basic Auth password' -AsSecureString
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    if ($plain.Length -lt 16) { throw 'Password length is below the local runner minimum.' }
    $env:BAKATA_QA_HTTP_USER = 'qa-review'
    $env:BAKATA_QA_HTTP_PASSWORD = $plain

    Write-Host 'Phase 1/2: interactive authorization in a visible local Chromium profile.'
    Write-Host 'Sign in to WordPress only in the browser window; do not paste credentials into this terminal.'
    & node $runner '--phase=authenticate' "--profile-dir=$profileDirectory"
    if ($LASTEXITCODE -ne 0) { throw 'BQA-08 interactive authorization did not complete; inspection was not run.' }

    Write-Host 'Phase 2/2: beginning the separately enforced read-only dashboard/Intelligence inspection.'
    & node $runner '--phase=inspect' "--profile-dir=$profileDirectory" "--report-dir=$reportDirectory"
    if ($LASTEXITCODE -ne 0) { throw 'BQA-08 inspection reported a failure; see the sanitized local report.' }
    Write-Host "Sanitized report retained at: $reportDirectory\report.json"
}
finally {
    Remove-Item Env:BAKATA_QA_HTTP_USER -ErrorAction SilentlyContinue
    Remove-Item Env:BAKATA_QA_HTTP_PASSWORD -ErrorAction SilentlyContinue
    if ($pointer -ne [IntPtr]::Zero) {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    }
    $plain = $null
    $secure = $null
    if (Test-Path -LiteralPath $profileDirectory) {
        Remove-Item -LiteralPath $profileDirectory -Recurse -Force
    }
}
