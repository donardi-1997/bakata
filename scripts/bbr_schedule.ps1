# BBR MVP: Windows scheduled worker (registration is explicit).
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)][string]$Root,
    [Parameter(Mandatory)][string]$Python,
    [Parameter(Mandatory)][string]$Session,
    [Parameter(Mandatory)][string]$Model,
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
if ($Session -notmatch '^ses_[A-Za-z0-9]+$' -or $Model -notmatch '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(#[A-Za-z0-9_.-]+)?$') {
    throw 'Invalid session or model'
}
$name = 'Bakata-BBR-MVP'
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$args = '--root "{0}" --cli "{1}" --session "{2}" --model "{3}" --apply-import' -f $Root,$cli,$Session,$Model
$action = New-ScheduledTaskAction -Execute $Python -Argument ('"{0}" {1}' -f $worker,$args) -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$repeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 2)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
$task = New-ScheduledTask -Action $action -Trigger @($trigger,$repeat) -Principal $principal -Settings $settings
if (-not $Install) {
    Write-Output 'Preview only: import and review; no model dispatch or publication.'
    $task
    return
}
if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
    throw 'Existing task: inspect before replacement'
}
if ($PSCmdlet.ShouldProcess($name,'Register import-only scheduled task')) {
    Register-ScheduledTask -TaskName $name -InputObject $task
}
