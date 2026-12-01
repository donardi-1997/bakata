# Weekly market intelligence run on a local Windows machine (Docker Desktop). Cost: USD 0.
# Usage: pwsh -File scripts/market-weekly.ps1 [-DataDir <dir>] [-Costs <csv>] [-Limit 40] [-Publish]
# Low-volume public queries only (robots.txt, >=5 s per host). Run data stays outside Git.
param(
    [string]$DataDir = (Join-Path $HOME '.bakata-market'),
    [string]$Costs = '',
    [ValidateRange(1, 60)][int]$Limit = 40,
    [switch]$Publish,
    [string]$Volume = 'bakata-market-view',
    [string]$DropiBridge = '',
    [string]$DropiStore = ''
)
$ErrorActionPreference = 'Stop'
# Scheduled runs: Docker Desktop may be stopped. Start it and wait up to 3 minutes.
docker info *> $null
if ($LASTEXITCODE -ne 0) {
    $desktop = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
    if (Test-Path $desktop) { Start-Process $desktop }
    for ($i = 0; $i -lt 36; $i++) { Start-Sleep 5; docker info *> $null; if ($LASTEXITCODE -eq 0) { break } }
    if ($LASTEXITCODE -ne 0) { throw 'Docker is not available; previous publication kept.' }
}
$repo = Split-Path -Parent $PSScriptRoot
$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
New-Item -ItemType Directory -Force $DataDir | Out-Null
$image = 'python:3.12-slim'
$mounts = @('-v', "$(Join-Path $repo 'services/intelligence'):/src:ro", '-v', "$(Join-Path $repo 'research'):/research:ro",
            '-v', "${DataDir}:/out")
$costArgs = @()
if ($Costs) {
    $costFile = Resolve-Path $Costs
    $mounts += @('-v', "$(Split-Path -Parent $costFile):/costs:ro")
    $costArgs = @('--costs', "/costs/$(Split-Path -Leaf $costFile)")
}
if ($DropiBridge) {
    if (-not $DropiStore) { throw '-DropiStore is required with -DropiBridge' }
    $bridge = Resolve-Path $DropiBridge
    $mounts += @('-v', "$(Split-Path -Parent $bridge):/dropi:ro")
    $costArgs += @('--dropi-bridge', "/dropi/$(Split-Path -Leaf $bridge)", '--dropi-store', $DropiStore)
}
docker run --rm -u 1000:1000 @mounts -w /tmp -e PYTHONPATH=/src $image python -m intelligence.market_run `
    --db /out/market.sqlite --commercial-db /out/commercial.sqlite `
    --candidates /research/catalog/product-candidates.json --limit $Limit @costArgs `
    --out "/out/report-$stamp.json"
if ($LASTEXITCODE -ne 0) { throw 'Market run failed; previous publication kept.' }
docker run --rm -u 1000:1000 @mounts -w /tmp -e PYTHONPATH=/src $image python -m intelligence.market_report `
    "/out/report-$stamp.json" --out "/out/report-$stamp.md"
if ($LASTEXITCODE -ne 0) { throw 'Report rendering failed.' }
if ($Publish) {
    # Named volume owned by www-data (33), 0750: Windows bind mounts cannot satisfy the panel's permission checks.
    docker run --rm -u 33:33 -v "$(Join-Path $repo 'services/intelligence'):/src:ro" -v "${DataDir}:/out:ro" `
        -v "${Volume}:/view" -w /tmp -e PYTHONPATH=/src $image python -m intelligence.market_publish `
        "/out/report-$stamp.json" --directory /view
    if ($LASTEXITCODE -ne 0) { throw 'Publication failed; previous publication kept.' }
}
Write-Output "Informe: $(Join-Path $DataDir "report-$stamp.md")"
