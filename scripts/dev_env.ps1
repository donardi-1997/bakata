# Usage (PowerShell 7):  . .\scripts\dev_env.ps1
# Refreshes the session PATH and exports the centralized Bakatá caches.
$repo = Split-Path -Parent $PSScriptRoot
$machinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
$env:PATH = (@($machinePath, $userPath) | Where-Object { $_ }) -join ';'

$cacheLines = & python "$PSScriptRoot\dev_cache.py" --shell powershell
foreach ($line in $cacheLines) { Invoke-Expression $line }

foreach ($dir in @((Join-Path $repo 'tools\bin'), (Join-Path $env:USERPROFILE '.local\bin'))) {
    if ((Test-Path $dir) -and (($env:PATH -split ';') -notcontains $dir)) {
        $env:PATH = "$dir;$env:PATH"
    }
}
Write-Host "Bakatá dev environment ready (caches: $env:UV_CACHE_DIR)"
