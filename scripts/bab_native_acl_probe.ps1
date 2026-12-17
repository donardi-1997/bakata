# Native trust ACL preflight. No ACL changes.
param([Parameter(Mandatory=$true)][string]$Manifest,
      [Parameter(Mandatory=$true)][string]$Interpreter,
      [Parameter(Mandatory=$true)][string]$Checkout,
      [Parameter(Mandatory=$true)][string]$Root)
$ErrorActionPreference = 'Stop'
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
$allowed = @($identity.User.Value, 'S-1-5-18', 'S-1-5-32-544')
$trustedInstaller = 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464'
$targets = @($Manifest,$Interpreter,$Checkout,$Root)
foreach ($name in @('bab_native_writer.py','bab.py','bbr_fs.py')) {
    $targets += Join-Path (Join-Path $Checkout 'scripts') $name
}
$paths = @{}
foreach ($target in $targets) {
    if (-not [IO.Path]::IsPathRooted($target)) { throw 'Absolute path required' }
    $current = Get-Item -LiteralPath $target -Force
    $paths[$current.FullName] = $true
    if (-not $current.PSIsContainer) { $current = $current.Directory }
    else { $current = $current.Parent }
    while ($null -ne $current) {
        if (-not $paths.ContainsKey($current.FullName)) { $paths[$current.FullName] = $false }
        $current = $current.Parent
    }
}
$issues = @()
foreach ($path in $paths.Keys) {
    $item = Get-Item -LiteralPath $path -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { $issues += 'reparse-point' }
    $acl = Get-Acl -LiteralPath $path
    $owner = $acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value
    if ($owner -notin $allowed -and $owner -ne $trustedInstaller) { $issues += 'untrusted-owner' }
    $mask = [int64]0x500D0156
    if ($item.PSIsContainer -and -not $paths[$path]) { $mask = $mask -band (-bnot [int64]4) }
    foreach ($rule in $acl.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -ne 'Allow') { continue }
        if ($rule.PropagationFlags -band [System.Security.AccessControl.PropagationFlags]::InheritOnly) { continue }
        if ($rule.IdentityReference.Value -notin $allowed -and ([int64]$rule.FileSystemRights -band $mask)) {
            $issues += 'untrusted-write-allow'
        }
    }
}
[pscustomobject]@{status=$(if ($issues.Count) {'blocked'} else {'acl-preflight-pass'}); checked=$paths.Count; findings=@($issues)} | ConvertTo-Json -Compress
if ($issues.Count) { exit 2 }
