param(
    [switch]$FocusCartCheckout,
    [switch]$Diagnostic,
    [switch]$AllowValidatedBatchRemove,
    [switch]$AllowValidatedBatchRemoveFullSuite
)
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

if (-not (Test-Path (Join-Path $PSScriptRoot 'node_modules/playwright/package.json'))) {
    throw 'Run npm ci in qa/ before this secure live runner.'
}
if ($FocusCartCheckout -and -not $Diagnostic) {
    throw 'Focused cart/checkout execution requires -Diagnostic; batch requests remain blocked.'
}
if ($AllowValidatedBatchRemove -and (-not $FocusCartCheckout -or -not $Diagnostic)) {
    throw '-AllowValidatedBatchRemove requires -FocusCartCheckout -Diagnostic.'
}
if ($AllowValidatedBatchRemoveFullSuite -and ($FocusCartCheckout -or -not $Diagnostic -or $AllowValidatedBatchRemove)) {
    throw '-AllowValidatedBatchRemoveFullSuite requires -Diagnostic, excludes -FocusCartCheckout, and cannot be combined with -AllowValidatedBatchRemove.'
}
$secure = Read-Host 'Enter QA Basic Auth password (hidden input; do not paste it into chat)' -AsSecureString
$ptr = [IntPtr]::Zero
$plain = $null
try {
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr)
    if ($plain.Length -lt 16) { throw 'Password length is below the local runner minimum.' }
    $env:BAKATA_QA_LIVE = 'YES_QA_ONLY'
    $env:BAKATA_QA_HTTP_USER = 'qa-review'
    $env:BAKATA_QA_HTTP_PASSWORD = $plain
    $runnerArgs = @()
    if ($FocusCartCheckout) { $runnerArgs += '--focus=cart-checkout' }
    if ($Diagnostic) { $runnerArgs += '--diagnostic' }
    if ($AllowValidatedBatchRemove) { $runnerArgs += '--allow-validated-batch-remove' }
    if ($AllowValidatedBatchRemoveFullSuite) { $runnerArgs += '--allow-validated-batch-remove-full-suite' }
    node qa/lightsail-smoke.mjs @runnerArgs
    if ($LASTEXITCODE -ne 0) { throw "Live QA smoke exited with code $LASTEXITCODE." }
}
finally {
    Remove-Item Env:BAKATA_QA_LIVE -ErrorAction SilentlyContinue
    Remove-Item Env:BAKATA_QA_HTTP_USER -ErrorAction SilentlyContinue
    Remove-Item Env:BAKATA_QA_HTTP_PASSWORD -ErrorAction SilentlyContinue
    if ($ptr -ne [IntPtr]::Zero) {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
    }
    $plain = $null
    $secure = $null
}
