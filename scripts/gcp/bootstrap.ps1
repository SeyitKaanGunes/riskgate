#Requires -Version 5.1
<#
.SYNOPSIS
    Runs scripts/gcp/bootstrap.sh inside the google/cloud-sdk container, so Windows needs only Docker Desktop.

.DESCRIPTION
    Mounts the repository at /workspace and keeps the gcloud login (volume riskgate-gcloud) and the
    OpenTofu binary and plugin cache (volume riskgate-tools) between runs. Every parameter maps to a
    bootstrap.sh flag; see infra/README.md for the full walkthrough. Safe to re-run.

.EXAMPLE
    .\scripts\gcp\bootstrap.ps1 -ProjectId riskgate-demo-2026 -GitLabProjectId 81234567

.EXAMPLE
    .\scripts\gcp\bootstrap.ps1 -ProjectId riskgate-demo-2026 -GitLabProjectId 81234567 -CreateProject -PlanOnly
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[a-z][a-z0-9-]{4,28}[a-z0-9]$')]
    [string] $ProjectId,

    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[1-9][0-9]*$')]
    [string] $GitLabProjectId,

    [ValidatePattern('^([1-9][0-9]*)?$')]
    [string] $GitLabNamespaceId = '',

    [string] $Region = 'us-central1',
    [string] $StateBucket = '',
    [string] $Image = '',
    [string] $OpsImage = '',
    [switch] $CreateProject,
    [switch] $PlanOnly,
    [switch] $Destroy,
    [switch] $Yes
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$CloudSdkImage = 'google/cloud-sdk:586.0.0-slim'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path

if ($PlanOnly -and $Destroy) {
    throw '-PlanOnly and -Destroy cannot be combined.'
}
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw 'Docker is required. Install Docker Desktop: https://docs.docker.com/desktop/setup/install/windows-install/'
}
docker info --format '{{.ServerVersion}}' *> $null
if ($LASTEXITCODE -ne 0) {
    throw 'The Docker daemon is not running. Start Docker Desktop and try again.'
}

$scriptArgs = @('--project', $ProjectId, '--gitlab-project-id', $GitLabProjectId, '--region', $Region)
$optional = [ordered]@{
    '--gitlab-namespace-id' = $GitLabNamespaceId
    '--state-bucket'        = $StateBucket
    '--image'               = $Image
    '--ops-image'           = $OpsImage
}
foreach ($flag in $optional.Keys) {
    if ($optional[$flag]) { $scriptArgs += @($flag, $optional[$flag]) }
}
if ($CreateProject) { $scriptArgs += '--create-project' }
if ($PlanOnly) { $scriptArgs += '--plan-only' }
if ($Destroy) { $scriptArgs += '--destroy' }
if ($Yes) { $scriptArgs += '--yes' }

# The gcloud login and the apply confirmation need a TTY; allocate one only when there is a console.
$dockerArgs = @('run', '--rm', '-i')
if (-not [Console]::IsInputRedirected -and -not [Console]::IsOutputRedirected) { $dockerArgs += '-t' }
$dockerArgs += @(
    '-v', "${RepoRoot}:/workspace",
    '-w', '/workspace',
    '-v', 'riskgate-gcloud:/root/.config/gcloud',
    '-v', 'riskgate-tools:/opt/riskgate',
    $CloudSdkImage,
    'bash', 'scripts/gcp/bootstrap.sh'
) + $scriptArgs

& docker @dockerArgs
exit $LASTEXITCODE
