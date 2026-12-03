function Remove-Bqa08Profile([string]$RunRoot, [string]$ProfileDirectory) {
    $tempRoot = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'Temp')).TrimEnd('\')
    $root = [IO.Path]::GetFullPath($RunRoot).TrimEnd('\')
    $profile = [IO.Path]::GetFullPath($ProfileDirectory).TrimEnd('\')
    $parent = [IO.Path]::GetDirectoryName($root)
    $name = [IO.Path]::GetFileName($root)
    if (-not [string]::Equals($parent, $tempRoot, [StringComparison]::OrdinalIgnoreCase) -or
        $name -cnotmatch '^Bakata-BQA08-[0-9a-f]{32}$' -or
        -not [string]::Equals($profile, (Join-Path $root 'profile'), [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Refusing to remove an unexpected BQA-08 profile path.'
    }
    if (-not (Test-Path -LiteralPath $profile)) { return }
    foreach ($path in @($root, $profile)) {
        if ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'Refusing to remove a reparse-point profile.'
        }
    }
    $links = @(Get-ChildItem -LiteralPath $profile -Force -Recurse |
        Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint })
    if ($links.Count -gt 0) { throw 'Refusing to remove a profile containing reparse points.' }
    Remove-Item -LiteralPath $profile -Recurse -Force -ErrorAction Stop
}
