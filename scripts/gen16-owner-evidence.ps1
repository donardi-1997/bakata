<#
.SYNOPSIS
  Owner read-only evidence capture for the Gen16 extraordinary succession.

.DESCRIPTION
  Reviewable, read-only companion to docs/bakata-gen16-extraordinary-succession.md.
  Every AWS call below is a read (identity, head/get/list metadata, invocation
  read, CloudTrail lookup). The script only writes local evidence files:
  raw captures under restricted\, and manifest.json + SHA256SUMS.txt under
  shared\. Nothing leaves this machine.

  The dedicated -Profile is mandatory in spirit: the value "default" is
  refused. Exit codes of every native call are checked; a non-zero code
  aborts except for the two optional head reads whose 404 is itself the
  recorded absence signal (their exit code lands in the manifest).

  CloudTrail lookup-events is the one paginated call (fixed event names);
  every other call passes --no-paginate so no listing can silently span
  pages. List-object-versions calls are pinned to one exact key prefix
  with max-keys 1 and no delimiter/marker arguments.

.PARAMETER Profile
  Dedicated AWS CLI profile for the owner read-only identity.
.PARAMETER OutRoot
  Local evidence root. restricted\ and shared\ are created inside it.
.PARAMETER CorrelationId
  Full 64-hex correlation id of the retained generation.
.PARAMETER CommandId
  Full SSM command id recorded by the retained latch row.
.PARAMETER LatchVersionId
  Optional exact latch VersionId for a pinned-version read.
.PARAMETER StartTime
  Optional CloudTrail lookup start (ISO 8601).
.PARAMETER EndTime
  Optional CloudTrail lookup end (ISO 8601).
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Profile,

    [Parameter(Mandatory = $true)]
    [string]$OutRoot,

    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{64}$')]
    [string]$CorrelationId,

    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')]
    [string]$CommandId,

    [string]$LatchVersionId,
    [string]$StartTime,
    [string]$EndTime,
    [string]$AccountId = '765761474007',
    [string]$Bucket = 'bakata-control-storage-packagebucket-e2v3ayi3y7c3',
    [string]$InstanceId = 'mi-00a0a0f9c8820db5c'
)

$ErrorActionPreference = 'Stop'

if ([string]::IsNullOrWhiteSpace($Profile) -or $Profile -eq 'default') {
    throw 'A dedicated non-default AWS profile is required (-Profile).'
}

$restrictedDir = Join-Path $OutRoot 'restricted'
$sharedDir = Join-Path $OutRoot 'shared'
New-Item -ItemType Directory -Force -Path $restrictedDir | Out-Null
New-Item -ItemType Directory -Force -Path $sharedDir | Out-Null

$captures = @()

function Invoke-AwsRead {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string[]]$AwsArgs,
        [switch]$Paginated,
        [switch]$AllowFailure
    )
    $allArgs = @($AwsArgs)
    if (-not $Paginated) { $allArgs += '--no-paginate' }
    $allArgs += @('--profile', $Profile)
    $outFile = Join-Path $restrictedDir ($Name + '.stdout.json')
    $errFile = Join-Path $restrictedDir ($Name + '.stderr.txt')
    & aws @allArgs 1> $outFile 2> $errFile
    $code = $LASTEXITCODE
    if ($code -ne 0 -and -not $AllowFailure) {
        throw "aws $Name failed with exit code $code (stderr in restricted/)"
    }
    $hash = (Get-FileHash -Algorithm SHA256 -Path $outFile).Hash.ToLowerInvariant()
    $bytes = (Get-Item -Path $outFile).Length
    $entry = [ordered]@{
        name      = $Name
        exit_code = $code
        sha256    = $hash
        bytes     = $bytes
        file      = "restricted/$Name.stdout.json"
    }
    $script:captures += $entry
    return $entry
}

$latchKey = 'observability/releases/production/dispatch-latch.json'
$receiptKey = "observability/releases/production/receipts/$CorrelationId.json"
$closeoutKey = "observability/releases/production/dispatch-closeout/$CorrelationId.json"

Invoke-AwsRead -Name 'sts-caller-identity' -AwsArgs @(
    'sts', 'get-caller-identity')

Invoke-AwsRead -Name 's3-head-latch' -AwsArgs @(
    's3api', 'head-object', '--bucket', $Bucket, '--key', $latchKey)

Invoke-AwsRead -Name 's3-get-latch-current' -AwsArgs @(
    's3api', 'get-object', '--bucket', $Bucket, '--key', $latchKey,
    '--expected-bucket-owner', $AccountId,
    (Join-Path $restrictedDir 'latch-current.body.json'))

if (-not [string]::IsNullOrWhiteSpace($LatchVersionId)) {
    Invoke-AwsRead -Name 's3-get-latch-version' -AwsArgs @(
        's3api', 'get-object', '--bucket', $Bucket, '--key', $latchKey,
        '--version-id', $LatchVersionId,
        '--expected-bucket-owner', $AccountId,
        (Join-Path $restrictedDir 'latch-version.body.json'))
}

Invoke-AwsRead -Name 's3-list-receipt-versions' -AwsArgs @(
    's3api', 'list-object-versions', '--bucket', $Bucket,
    '--prefix', $receiptKey, '--max-keys', '1',
    '--expected-bucket-owner', $AccountId)

Invoke-AwsRead -Name 's3-list-closeout-versions' -AwsArgs @(
    's3api', 'list-object-versions', '--bucket', $Bucket,
    '--prefix', $closeoutKey, '--max-keys', '1',
    '--expected-bucket-owner', $AccountId)

Invoke-AwsRead -Name 's3-head-receipt' -AllowFailure -AwsArgs @(
    's3api', 'head-object', '--bucket', $Bucket, '--key', $receiptKey)

Invoke-AwsRead -Name 's3-head-closeout' -AllowFailure -AwsArgs @(
    's3api', 'head-object', '--bucket', $Bucket, '--key', $closeoutKey)

Invoke-AwsRead -Name 'ssm-get-command-invocation' -AwsArgs @(
    'ssm', 'get-command-invocation',
    '--command-id', $CommandId, '--instance-id', $InstanceId)

Invoke-AwsRead -Name 'ssm-describe-instance' -AwsArgs @(
    'ssm', 'describe-instance-information',
    '--filters', "Key=InstanceIds,Values=$InstanceId")

# CloudTrail: paginated lookup for the two fixed event names only. The
# event-name strings below are lookup filters for a read call, nothing else.
foreach ($eventName in @('SendCommand', 'GetCommandInvocation')) {
    $cloudTrailArgs = @(
        'cloudtrail', 'lookup-events',
        '--lookup-attributes', "AttributeKey=EventName,AttributeValue=$eventName")
    if (-not [string]::IsNullOrWhiteSpace($StartTime)) {
        $cloudTrailArgs += @('--start-time', $StartTime)
    }
    if (-not [string]::IsNullOrWhiteSpace($EndTime)) {
        $cloudTrailArgs += @('--end-time', $EndTime)
    }
    Invoke-AwsRead -Name ("cloudtrail-" + $eventName.ToLowerInvariant()) `
        -Paginated -AwsArgs $cloudTrailArgs
}

$manifest = [ordered]@{
    schema         = 'bakata-gen16-owner-evidence-manifest-v1'
    profile        = $Profile
    account        = $AccountId
    bucket         = $Bucket
    correlation_id = $CorrelationId
    command_id     = $CommandId
    instance_id    = $InstanceId
    generated_at   = [DateTime]::UtcNow.ToString('o')
    captures       = $captures
    restricted_dir = 'restricted/'
    shared_dir     = 'shared/'
}

$manifestJson = ($manifest | ConvertTo-Json -Depth 6)
Set-Content -Path (Join-Path $sharedDir 'manifest.json') -Value $manifestJson -Encoding utf8
Set-Content -Path (Join-Path $OutRoot 'manifest.json') -Value $manifestJson -Encoding utf8

$sumLines = @()
foreach ($entry in $captures) {
    $sumLines += ("{0}  {1}" -f $entry.sha256, $entry.file)
}
Set-Content -Path (Join-Path $sharedDir 'SHA256SUMS.txt') -Value $sumLines -Encoding utf8
Set-Content -Path (Join-Path $OutRoot 'SHA256SUMS.txt') -Value $sumLines -Encoding utf8

Write-Output "evidence written under $OutRoot (restricted/ raw captures, shared/ manifest)"
