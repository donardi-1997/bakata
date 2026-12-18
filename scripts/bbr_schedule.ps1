# BBR MVP: Windows scheduled worker (registration is explicit).
[CmdletBinding(SupportsShouldProcess, DefaultParameterSetName = 'Single')]
param(
    [Parameter(Mandatory)][string]$Root,
    [Parameter(Mandatory)][string]$Python,
    [Parameter(Mandatory, ParameterSetName = 'Single')]
    [Parameter(ParameterSetName = 'Continuous')]
    [string]$Session,
    [Parameter(Mandatory, ParameterSetName = 'Single')]
    [Parameter(ParameterSetName = 'Continuous')]
    [string]$Model,
    [Parameter(ParameterSetName = 'Continuous')][switch]$Continuous,
    [switch]$EnableDispatch,
    [switch]$PublishStructured,
    [switch]$Replace,
    [switch]$Install
)
$ErrorActionPreference = 'Stop'
$worker = Join-Path $PSScriptRoot 'bbr_worker.py'
$cli = Join-Path $env:APPDATA 'ai.opencode.desktop\cli\2.4.5-x64\opencode-cli.exe'
foreach ($p in @($Root,$Python,$worker,$cli)) {
    if (-not [IO.Path]::IsPathRooted($p) -or $p.Contains('"') -or $p.EndsWith('\') -or -not (Test-Path -LiteralPath $p)) {
        throw 'Invalid local path'
    }
}
if ($Continuous) {
    if ($PSBoundParameters.ContainsKey('Session') -or $PSBoundParameters.ContainsKey('Model')) {
        throw 'Continuous mode uses per-agent routes from bbr-sessions.json: remove -Session and -Model'
    }
    if (-not $EnableDispatch) {
        throw 'Continuous mode requires -EnableDispatch'
    }
} elseif ($Session -notmatch '^ses_[A-Za-z0-9]+$' -or $Model -notmatch '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(#[A-Za-z0-9_.-]+)?$') {
    throw 'Invalid session or model'
}
$name = 'Bakata-BBR-MVP'
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
if ($Continuous) {
    $workerArgs = '--root "{0}" --cli "{1}" --apply-import --enable-dispatch --continuous --cycles 60 --interval 30' -f $Root,$cli
} else {
    $workerArgs = '--root "{0}" --cli "{1}" --session "{2}" --model "{3}" --apply-import' -f $Root,$cli,$Session,$Model
    if ($EnableDispatch) { $workerArgs += ' --enable-dispatch' }
}
if ($PublishStructured) { $workerArgs += ' --publish-structured' }
$action = New-ScheduledTaskAction -Execute $Python -Argument ('"{0}" {1}' -f $worker,$workerArgs) -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$repeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 2)
$repeat.Repetition.StopAtDurationEnd = $false
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 3) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
$task = New-ScheduledTask -Action $action -Trigger @($trigger,$repeat) -Principal $principal -Settings $settings
if (-not $Install) {
    Write-Output ('Preview only: dispatch={0}; structured publication={1}' -f $EnableDispatch,$PublishStructured)
    $task
    return
}
$existing = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
if ($existing -and -not $Replace) { throw 'Existing task: explicit Replace required' }
if ($existing -and $existing.State -eq 'Running') { throw 'Wait for current cycle to finish' }
if ($PSCmdlet.ShouldProcess($name,'Register BBR scheduled task')) {
    if ($existing) {
        Set-ScheduledTask -TaskName $name -Action $action -Trigger @($trigger,$repeat) -Principal $principal -Settings $settings
    } else {
        Register-ScheduledTask -TaskName $name -InputObject $task
    }
}
