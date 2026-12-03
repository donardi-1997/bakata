param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]] $OpenCodeArgs
)

$ErrorActionPreference = "Stop"
$previousProfile = [Environment]::GetEnvironmentVariable("OMO_PROFILE", "Process")
$exitCode = 1

try {
    $env:OMO_PROFILE = "bakata-gpt6-luna-high"
    if ($OpenCodeArgs.Count -eq 0) {
        & opencode --agent bakata-director
    }
    else {
        & opencode @OpenCodeArgs
    }
    $exitCode = $LASTEXITCODE
    if ($null -eq $exitCode) {
        $exitCode = 0
    }
}
finally {
    if ($null -eq $previousProfile) {
        Remove-Item Env:OMO_PROFILE -ErrorAction SilentlyContinue
    }
    else {
        $env:OMO_PROFILE = $previousProfile
    }
}

exit $exitCode
