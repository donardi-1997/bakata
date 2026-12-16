# Refresco del agregado BAB para el portal de Control (PR5, frescura BAB).
# Invoca el publicador existente; no incrusta ni guarda credenciales: usa el
# perfil AWS ya configurado en el equipo (`--profile bakata`).
#
# Registro por el operador (NO lo hace este repo ni este script). Cada 10 min,
# interactivo /it sin contrasena almacenada; el mutex de este script impide
# instancias solapadas (una segunda corrida sale con 75 sin publicar):
#   schtasks /Create /TN "BakataBabAggregateRefresh" /TR "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"<REPO>\scripts\bab_aggregate_refresh.ps1\"" /SC MINUTE /MO 10 /IT /RL LIMITED /F
# Sustituir <REPO> por la raiz del checkout (p. ej. C:\Users\<usuario>\Documents\Bakata).
# El mutex es local a la sesion de inicio (sin prefijo Global\): con /IT cubre
# la tarea y la corrida manual en la sesion normal; una segunda sesion RDP
# podria solapar, pero las guardas CAS/monotonicas del publicador protegen
# el objeto publicado.
#
# Fallback si solo hay sesion interactiva: sin tarea registrada, republicar en
# cada checkpoint A2 ejecutando este script a mano; entre tanto el portal
# muestra el vencimiento real (BAB > 900 s, captura P1 > 1 h), nunca fresco falso.
#
# Codigos de salida: 75 = ya hay una corrida en curso (mutex), sin publicar;
# 127 = publicador no ejecutable; cualquier otro es el passthrough del
# publicador (0 validado/publicado, 2 bloqueado o reconciliacion requerida).
#
# Modo simulado sin AWS: -DryRun omite --publish (solo valida en local).
param(
    [switch]$DryRun,
    [string]$LogPath = '',
    [string]$Python = 'python',
    [string]$MutexName = 'BakataBabAggregateRefresh'
)
$ErrorActionPreference = 'Continue'
$AlreadyRunningExitCode = 75

if (-not $LogPath) {
    $base = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA }
            elseif ($env:TEMP) { Split-Path -Parent $env:TEMP }
            else { Join-Path $HOME 'AppData\Local' }
    $LogPath = Join-Path $base 'Temp\opencode\bab-aggregate-refresh.log'
}

function Write-RefreshLog {
    param([int]$Exit, [string]$Mode, $State, $PublishedVersion)
    try {
        $dir = Split-Path -Parent $LogPath
        if ($dir) { New-Item -ItemType Directory -Force $dir | Out-Null }
        $entry = [ordered]@{
            timestamp = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
            exit = $Exit
            mode = $Mode
            state = $State
            published_version = $PublishedVersion
        }
        [System.IO.File]::AppendAllText($LogPath, (($entry | ConvertTo-Json -Compress) + [Environment]::NewLine), (New-Object System.Text.UTF8Encoding($false)))
    } catch {}
}

$repoRoot = Split-Path -Parent $PSScriptRoot
$publisher = Join-Path $repoRoot 'scripts\publish_bab_aggregate.py'
$pubArgs = @($publisher, '--profile', 'bakata')
if (-not $DryRun) { $pubArgs = @($publisher, '--publish', '--profile', 'bakata') }

$exitCode = 0
$mutex = $null
$acquired = $false
try {
    $mutex = New-Object System.Threading.Mutex($false, $MutexName)
    try { $acquired = $mutex.WaitOne(0) }
    catch [System.Threading.AbandonedMutexException] { $acquired = $true }
    if (-not $acquired) {
        Write-RefreshLog -Exit $AlreadyRunningExitCode -Mode 'skipped' `
            -State 'skipped-already-running' -PublishedVersion $null
        $exitCode = $AlreadyRunningExitCode
    } else {
        $mode = if ($DryRun) { 'dry-run' } else { 'publish' }
        $lines = $null
        Push-Location $repoRoot
        try { $lines = & $Python @pubArgs 2>$null; $exitCode = $LASTEXITCODE }
        catch { $exitCode = 127 }
        finally { Pop-Location }
        if ($null -eq $exitCode) { $exitCode = 127 }
        foreach ($line in $lines) { Write-Output $line }
        $state = $null
        $publishedVersion = $null
        $lineList = @($lines | Where-Object { $null -ne $_ })
        for ($i = $lineList.Count - 1; $i -ge 0; $i--) {
            $line = $lineList[$i]
            try {
                $parsed = ($line | ConvertFrom-Json)
                if ($parsed -and ($parsed.PSObject.Properties['state'] -or $parsed.PSObject.Properties['published_version'])) {
                    if ($parsed.state -is [string] -and $parsed.state -match '^[A-Za-z0-9-]{1,80}$') { $state = $parsed.state }
                    if ($parsed.published_version -is [string] -and $parsed.published_version -match '^[A-Za-z0-9._+\-/=]{1,256}$') { $publishedVersion = $parsed.published_version }
                    break
                }
            } catch {}
        }
        Write-RefreshLog -Exit $exitCode -Mode $mode -State $state -PublishedVersion $publishedVersion
    }
} finally {
    if ($acquired -and $mutex) { try { $mutex.ReleaseMutex() } catch {} }
    if ($mutex) { $mutex.Dispose() }
}
exit $exitCode
