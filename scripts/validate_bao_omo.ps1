$ErrorActionPreference = "Stop"

$projectRoot = Split-Path $PSScriptRoot -Parent
$configPath = Join-Path $projectRoot ".omo\omo.jsonc"
$configPath = [IO.Path]::GetFullPath($configPath)
if (-not (Test-Path -LiteralPath $configPath -PathType Leaf)) {
    throw "Missing generated OMO project config: $configPath"
}

$config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json -ErrorAction Stop
$profiles = @($config.profiles.PSObject.Properties)
if ($profiles.Count -ne 1) {
    throw "Expected exactly one generated BAO OMO profile."
}
$profileName = $profiles[0].Name
$profile = $profiles[0].Value
$expectedModel = "openai/gpt-6-luna"
$expectedCategories = @(
    "artistry",
    "deep-high",
    "deep-low",
    "quick",
    "ultrabrain",
    "unspecified-high",
    "unspecified-low",
    "visual-engineering",
    "writing"
)
$expectedBuiltinAgents = @(
    "atlas",
    "explore",
    "hephaestus",
    "librarian",
    "metis",
    "momus",
    "multimodal-looker",
    "oracle",
    "prometheus",
    "sisyphus",
    "sisyphus-junior"
)
$expectedOmoAgents = @(
    "OpenCode-Builder",
    "atlas",
    "build",
    "explore",
    "hephaestus",
    "librarian",
    "metis",
    "momus",
    "multimodal-looker",
    "oracle",
    "plan",
    "prometheus",
    "sisyphus",
    "sisyphus-junior"
)

$actualOmoAgents = @($profile.agents.PSObject.Properties.Name | Sort-Object)
$sortedExpectedOmoAgents = @($expectedOmoAgents | Sort-Object)
if (($actualOmoAgents -join ",") -ne ($sortedExpectedOmoAgents -join ",")) {
    throw "Generated OMO agent inventory differs from the audited inventory."
}
foreach ($name in $expectedOmoAgents) {
    $route = $profile.agents.$name
    if ($route.model -ne $expectedModel -or $route.variant -ne "high" -or
        @($route.models).Count -ne 1 -or
        $route.models[0].model -ne "$expectedModel`:high" -or
        $route.models[0].reasoning -ne "high" -or
        @($route.PSObject.Properties.Name) -contains "fallback_models") {
        throw "Invalid OMO agent route in profile: $name"
    }
}
foreach ($name in @($profile.categories.PSObject.Properties.Name)) {
    $route = $profile.categories.$name
    if ($route.model -ne $expectedModel -or $route.variant -ne "high" -or
        @($route.models).Count -ne 1 -or
        $route.models[0].model -ne $expectedModel -or
        $route.models[0].reasoning -ne "high" -or
        @($route.PSObject.Properties.Name) -contains "fallback_models") {
        throw "Invalid OMO category route in profile: $name"
    }
}
$actualCategories = @($profile.categories.PSObject.Properties.Name | Sort-Object)
$sortedExpectedCategories = @($expectedCategories | Sort-Object)
if (($actualCategories -join ",") -ne ($sortedExpectedCategories -join ",")) {
    throw "Generated OMO category inventory differs from the audited inventory."
}
$pluginSettings = $profile.PSObject.Properties['[opencode]'].Value
if (-not $pluginSettings -or $pluginSettings.model_fallback -ne $false -or
    $pluginSettings.background_task.defaultConcurrency -ne 2 -or
    $pluginSettings.background_task.providerConcurrency.openai -ne 2 -or
    $pluginSettings.background_task.modelConcurrency.$expectedModel -ne 2 -or
    $pluginSettings.background_task.maxDepth -ne 1 -or
    $pluginSettings.background_task.maxLiveDescendantsPerRoot -ne 2 -or
    $pluginSettings.team_mode.enabled -ne $false) {
    throw "OMO profile fallback, worker limit, or team-mode settings differ from the audited policy."
}

$omoCommand = Get-Command "oh-my-openagent" -ErrorAction SilentlyContinue
$omoCli = if ($omoCommand) { $omoCommand.Source } else { $null }
if (-not $omoCli) {
    $cacheHome = if ($env:XDG_CACHE_HOME) { $env:XDG_CACHE_HOME } else { Join-Path $HOME ".cache" }
    $cacheRoots = @(
        (Join-Path $cacheHome "opencode\npm\oh-my-openagent@latest"),
        (Join-Path $env:LOCALAPPDATA "Temp\opencode\npm\oh-my-openagent@latest")
    )
    foreach ($cacheRoot in $cacheRoots) {
        $omoCli = Get-ChildItem -LiteralPath $cacheRoot -Directory -ErrorAction SilentlyContinue |
            Sort-Object LastWriteTime -Descending |
            ForEach-Object { Join-Path $_.FullName "node_modules\.bin\oh-my-openagent.cmd" } |
            Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } |
            Select-Object -First 1
        if ($omoCli) {
            break
        }
    }
}
if (-not $omoCli) {
    throw "OMO CLI not found. Install oh-my-openagent before running this check."
}

$previousProfile = [Environment]::GetEnvironmentVariable("OMO_PROFILE", "Process")
$beforeHash = (Get-FileHash -LiteralPath $configPath -Algorithm SHA256).Hash
$backupCountBefore = @(Get-ChildItem (Split-Path $configPath) -Filter "omo.jsonc.bak.*" -File -ErrorAction SilentlyContinue).Count
try {
    Push-Location $projectRoot
    $env:OMO_PROFILE = $profileName
    $raw = (& $omoCli doctor --verbose --json --platform opencode 2>$null | Out-String)
    $doctorExitCode = $LASTEXITCODE
    if ($doctorExitCode -ne 0) {
        throw "OMO doctor failed (exit $doctorExitCode); details suppressed."
    }
    $doctor = $raw | ConvertFrom-Json -ErrorAction Stop
}
finally {
    Pop-Location
    if ($null -eq $previousProfile) {
        Remove-Item Env:OMO_PROFILE -ErrorAction SilentlyContinue
    }
    else {
        $env:OMO_PROFILE = $previousProfile
    }
}

$configChecks = @($doctor.results | Where-Object { $_.name -eq "Configuration" })
if ($configChecks.Count -lt 1 -or @($configChecks | Where-Object { $_.status -ne "pass" }).Count -gt 0) {
    throw "OMO configuration did not pass validation."
}
$models = @($doctor.results | Where-Object { $_.name -eq "Models" }) | Select-Object -First 1
if (-not $models -or $models.status -ne "pass") {
    throw "OMO model-resolution diagnostic did not pass."
}

$section = ""
$agentRows = @{}
$categoryRows = @{}
foreach ($detail in $models.details) {
    $line = [string]$detail
    if ($line.Trim() -eq "Agents:") {
        $section = "agents"
        continue
    }
    if ($line.Trim() -eq "Categories:") {
        $section = "categories"
        continue
    }
    if ($line -match '^\s*\S+\s+(?<name>[A-Za-z0-9-]+):\s+(?<model>\S+)(?:\s+\((?<variant>[^)]+)\))?') {
        $entry = @{
            model = $Matches["model"]
            variant = $Matches["variant"]
        }
        if ($section -eq "agents") {
            $agentRows[$Matches["name"]] = $entry
        }
        elseif ($section -eq "categories") {
            $categoryRows[$Matches["name"]] = $entry
        }
    }
}

foreach ($name in $expectedBuiltinAgents) {
    $entry = $agentRows[$name]
    if (-not $entry -or $entry.model -ne "$expectedModel`:high") {
        throw "OMO doctor did not resolve the pinned model chain for built-in agent: $name"
    }
}
if ($agentRows.Count -ne $expectedBuiltinAgents.Count) {
    throw "OMO doctor returned an unexpected built-in agent inventory."
}
foreach ($name in $expectedCategories) {
    $entry = $categoryRows[$name]
    if (-not $entry -or $entry.model -ne $expectedModel -or $entry.variant -ne "high") {
        throw "OMO doctor did not resolve GPT-6 Luna HIGH for category: $name"
    }
}

$afterHash = (Get-FileHash -LiteralPath $configPath -Algorithm SHA256).Hash
$backupCountAfter = @(Get-ChildItem (Split-Path $configPath) -Filter "omo.jsonc.bak.*" -File -ErrorAction SilentlyContinue).Count
if ($beforeHash -ne $afterHash -or $backupCountBefore -ne $backupCountAfter) {
    throw "OMO validation changed the project config or created migration backups."
}

Write-Output "PASS: OMO profile '$profileName' has 14 pinned agent routes; doctor resolves 11 built-in chains to openai/gpt-6-luna:high and 9 categories to openai/gpt-6-luna (high)."
Write-Output "Configuration-only diagnostic; no model prompt or inference was sent."
