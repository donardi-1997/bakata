# Requires: OpenSSH client, AWS CLI v2 authenticated for account 765761474007.
# Run from the operator workstation. Pulls the latest verified PROD backup over
# SSH, uploads it to S3 with AES256, proves the round-trip SHA-256 and removes
# local copies.
param(
  [string]$SshHost = "bakata-prod",
  [string]$Bucket = "bakata-dev-backups-765761474007-us-east-1",
  [string]$Prefix = "prod4gb"
)
$ErrorActionPreference = "Stop"
$work = Join-Path $env:TEMP ("bakata-offhost-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $work | Out-Null
try {
  $name = ssh -o BatchMode=yes $SshHost 'd=$(sudo find /var/lib/bakata/cutover-backup/scheduled -maxdepth 1 -mindepth 1 -type d -name "backup-*" | sort | tail -1); [ -n "$d" ] && basename "$d"'
  if (-not $name) { throw "no scheduled backup found on host" }
  $stage = "/var/tmp/offhost-$name"
  ssh -o BatchMode=yes $SshHost "sudo rm -rf $stage; sudo cp -a /var/lib/bakata/cutover-backup/scheduled/$name $stage && sudo chown -R ubuntu:ubuntu $stage && sudo chmod -R u=rwX,go= $stage"
  scp -o BatchMode=yes "${SshHost}:${stage}/*" $work
  ssh -o BatchMode=yes $SshHost "sudo rm -rf $stage"

  $expected = @{}
  foreach ($line in Get-Content (Join-Path $work "SHA256SUMS")) {
    if ($line -notmatch '^([0-9a-f]{64})\s+(.+)$') { throw "bad manifest line" }
    $expected[$Matches[2].Trim()] = $Matches[1]
  }
  foreach ($file in $expected.Keys) {
    $actual = (Get-FileHash (Join-Path $work $file) -Algorithm SHA256).Hash.ToLower()
    if ($actual -ne $expected[$file]) { throw "local hash mismatch for $file" }
  }

  foreach ($f in @("database.sql.gz","wordpress.tar.gz","SHA256SUMS","receipt.json","restore-drill.json")) {
    if (Test-Path (Join-Path $work $f)) {
      aws s3 cp (Join-Path $work $f) "s3://$Bucket/$Prefix/$name/$f" --sse AES256 --only-show-errors
    }
  }
  foreach ($f in $expected.Keys) {
    $back = Join-Path $work ("roundtrip-" + $f)
    aws s3 cp "s3://$Bucket/$Prefix/$name/$f" $back --only-show-errors
    $actual = (Get-FileHash $back -Algorithm SHA256).Hash.ToLower()
    if ($actual -ne $expected[$f]) { throw "round-trip mismatch for $f" }
    Remove-Item $back
  }
  Write-Output "offhost-ok s3://$Bucket/$Prefix/$name"
}
finally {
  Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
}
