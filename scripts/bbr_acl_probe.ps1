# Read-only preflight; no ACL changes. Run as the intended BBR operator.
param([Parameter(Mandatory=$true)][string]$Root)
$ErrorActionPreference = 'Stop'
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
$allowed = @($identity.User.Value, 'S-1-5-18', 'S-1-5-32-544')
$policy = Join-Path $Root 'bbr-policy.json'
$writeMask = [int64]0x500D0156
$issues = @()
$paths = @($policy)
$current = Get-Item -LiteralPath $Root -Force
while ($null -ne $current) {
    $paths += $current.FullName
    $current = $current.Parent
}
foreach ($path in $paths) {
    $item = Get-Item -LiteralPath $path -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        $issues += 'reparse-point'
    }
    $acl = Get-Acl -LiteralPath $path
    $owner = $acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value
    if ($owner -notin $allowed -and $owner -ne 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464') {
        $issues += 'untrusted-owner'
    }
    foreach ($rule in $acl.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -ne 'Allow') { continue }
        if ($rule.PropagationFlags -band [System.Security.AccessControl.PropagationFlags]::InheritOnly) { continue }
        if ($rule.IdentityReference.Value -notin $allowed -and ([int64]$rule.FileSystemRights -band $writeMask)) {
            $issues += 'untrusted-write-allow'
        }
    }
}
[pscustomobject]@{status= $(if ($issues.Count) {'blocked'} else {'acl-preflight-pass'}); checked=$paths.Count; findings=@($issues)} | ConvertTo-Json -Compress
if ($issues.Count) { exit 2 }
