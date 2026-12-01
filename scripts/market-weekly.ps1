# Weekly market intelligence run on a local Windows machine (Docker Desktop). Cost: USD 0.
# Usage: pwsh -File scripts/market-weekly.ps1 [-DataDir <dir>] [-Costs <csv>] [-Limit 40] [-Publish]
# Low-volume public queries only (robots.txt, >=5 s per host). Run data stays outside Git.
param(
    [string]$DataDir = (Join-Path $HOME '.bakata-market'),
    [string]$Costs = '',
    [ValidateRange(1, 60)][int]$Limit = 40,
    [switch]$Publish,
    [string]$Volume = 'bakata-market-view'
)
$ErrorActionPreference = 'Stop'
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
