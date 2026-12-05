param(
    [Parameter(Mandatory = $true)][string]$RunRoot,
    [Parameter(Mandatory = $true)][string]$ProfileDirectory
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'bqa08-profile-cleanup.ps1')
Remove-Bqa08Profile $RunRoot $ProfileDirectory
