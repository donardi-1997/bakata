# Requires: OpenSSH client, AWS CLI v2 authenticated for account 765761474007.
# Run from the operator workstation. Pulls the latest verified PROD backup over
# SSH, uploads it to S3 with AES256 and a stored SHA256 checksum, proves the
# round-trip SHA-256 and removes local copies.
#
# Receipt contract: the on-host producer runs before any upload, so it cannot
# know S3 VersionIds (it emits version "null" pre-upload markers). This script
# is the upload-time builder, following scripts/candidate_remote_s3.py: it
# uploads the payloads first, captures each returned VersionId via
# head-object, then writes the final receipt.json carrying schema
# "bakata-remote-backup-v1", candidate "bakata-prod-4gb", backup, the legacy
# prod4gb fields, and per-object {bytes, sha256, version} computed from the
# actual local bytes. A file cannot embed its own hash/version, so the
# receipt.json object entry names the local (predecessor) receipt bytes and
# the VersionId returned by uploading them; the augmented receipt uploaded
# afterwards supersedes that version. The restore-drill-receipt.json entry is
# included only when a drill object is present in this run; when absent it is
# omitted and collector integrity honestly stays "unknown" (never fabricated).
param(
  [string]$SshHost = "bakata-prod",
  [string]$Bucket = "bakata-dev-backups-765761474007-us-east-1",
  [string]$Prefix = "prod4gb"
)
$ErrorActionPreference = "Stop"
$Account = "765761474007"
$work = Join-Path $env:TEMP ("bakata-offhost-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $work | Out-Null
function Upload-Object([string]$Local, [string]$Key) {
  aws s3 cp $Local "s3://$Bucket/$Key" --sse AES256 --checksum-algorithm SHA256 --expected-bucket-owner $Account --only-show-errors
  if ($LASTEXITCODE -ne 0) { throw "upload failed for $Key" }
  $head = aws s3api head-object --bucket $Bucket --key $Key --expected-bucket-owner $Account --output json | ConvertFrom-Json
  if (-not $head.VersionId -or $head.VersionId -eq "null") { throw "missing S3 VersionId for $Key" }
  return $head.VersionId
}
function Object-Entry([string]$Local, [string]$Version) {
  return [ordered]@{
    bytes   = (Get-Item $Local).Length
    sha256  = (Get-FileHash $Local -Algorithm SHA256).Hash.ToLower()
    version = $Version
  }
}
try {
  $name = ssh -o BatchMode=yes $SshHost 'd=$(sudo find /var/lib/bakata/cutover-backup/scheduled -maxdepth 1 -mindepth 1 -type d -name "backup-*" | sort | tail -1); [ -n "$d" ] && basename "$d"'
  if (-not $name) { throw "no scheduled backup found on host" }
  $name = $name.Trim()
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
  foreach ($file in @("database.sql.gz", "wordpress.tar.gz")) {
    if (-not $expected.ContainsKey($file)) { throw "payload missing from SHA256SUMS: $file" }
  }

  # Drill is a separate manual step: include it only if present in this run,
  # under the contract name restore-drill-receipt.json.
  $drillLocal = $null
  if (Test-Path (Join-Path $work "restore-drill-receipt.json")) {
    $drillLocal = Join-Path $work "restore-drill-receipt.json"
  }

  $versions = @{}
  foreach ($f in @("database.sql.gz", "wordpress.tar.gz", "SHA256SUMS")) {
    $versions[$f] = Upload-Object (Join-Path $work $f) "$Prefix/$name/$f"
  }
  if ($drillLocal) {
    $versions["restore-drill-receipt.json"] = Upload-Object $drillLocal "$Prefix/$name/restore-drill-receipt.json"
  }

  $localReceiptPath = Join-Path $work "receipt.json"
  if (-not (Test-Path $localReceiptPath)) { throw "receipt.json missing in pulled backup" }
  $localReceipt = Get-Content $localReceiptPath -Raw | ConvertFrom-Json
  $receiptVersion = Upload-Object $localReceiptPath "$Prefix/$name/receipt.json"

  $remote = [ordered]@{}
  $remote["schema"] = "bakata-remote-backup-v1"
  $remote["candidate"] = "bakata-prod-4gb"
  $remote["backup"] = $name
  if ($localReceipt.PSObject.Properties["producer_schema"]) {
    $remote["producer_schema"] = $localReceipt.producer_schema
  } elseif ($localReceipt.PSObject.Properties["schema"]) {
    $remote["producer_schema"] = $localReceipt.schema
  } else {
    $remote["producer_schema"] = "bakata-prod4gb-backup-v1"
  }
  foreach ($field in @("created", "host", "source_commit", "wp", "db_client", "db_tables_in_dump", "wp_files_in_tar", "containers")) {
    if ($localReceipt.PSObject.Properties[$field]) { $remote[$field] = $localReceipt.$field }
  }
  foreach ($prop in $localReceipt.PSObject.Properties) {
    if ($prop.Name -notin @("schema", "candidate", "backup", "objects", "producer_schema", "offhost", "created", "host", "source_commit", "wp", "db_client", "db_tables_in_dump", "wp_files_in_tar", "containers")) {
      $remote[$prop.Name] = $prop.Value
    }
  }
  $remote["offhost"] = "uploaded"
  $objects = [ordered]@{}
  $objects["database.sql.gz"] = Object-Entry (Join-Path $work "database.sql.gz") $versions["database.sql.gz"]
  $objects["wordpress.tar.gz"] = Object-Entry (Join-Path $work "wordpress.tar.gz") $versions["wordpress.tar.gz"]
  $objects["receipt.json"] = Object-Entry $localReceiptPath $receiptVersion
  if ($drillLocal) {
    $objects["restore-drill-receipt.json"] = Object-Entry $drillLocal $versions["restore-drill-receipt.json"]
  }
  $remote["objects"] = $objects

  $finalPath = Join-Path $work "receipt.remote.json"
  $json = ($remote | ConvertTo-Json -Depth 10) + "`n"
  [System.IO.File]::WriteAllText($finalPath, $json, (New-Object System.Text.UTF8Encoding($false)))
  $finalVersion = Upload-Object $finalPath "$Prefix/$name/receipt.json"

  foreach ($f in $expected.Keys) {
    $back = Join-Path $work ("roundtrip-" + $f)
    aws s3 cp "s3://$Bucket/$Prefix/$name/$f" $back --only-show-errors
    if ($LASTEXITCODE -ne 0) { throw "round-trip download failed for $f" }
    $actual = (Get-FileHash $back -Algorithm SHA256).Hash.ToLower()
    if ($actual -ne $expected[$f]) { throw "round-trip mismatch for $f" }
    Remove-Item $back
  }
  $receiptBack = Join-Path $work "roundtrip-receipt.json"
  aws s3 cp "s3://$Bucket/$Prefix/$name/receipt.json" $receiptBack --only-show-errors
  if ($LASTEXITCODE -ne 0) { throw "round-trip receipt download failed" }
  $uploaded = Get-Content $receiptBack -Raw | ConvertFrom-Json
  if ($uploaded.schema -ne "bakata-remote-backup-v1" -or $uploaded.candidate -ne "bakata-prod-4gb" -or $uploaded.backup -ne $name) {
    throw "round-trip receipt contract mismatch"
  }
  foreach ($f in @("database.sql.gz", "wordpress.tar.gz")) {
    $row = $uploaded.objects.PSObject.Properties[$f].Value
    if (-not $row -or $row.sha256 -ne $expected[$f]) { throw "round-trip receipt object mismatch for $f" }
  }
  Write-Output "offhost-ok s3://$Bucket/$Prefix/$name receipt-version=$finalVersion"
}
finally {
  Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
}
