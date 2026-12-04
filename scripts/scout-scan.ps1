<#
.SYNOPSIS
  Vulnerability analysis of the three images with Docker Scout; reports saved for the WP2 report.

.EXAMPLE
  docker compose --profile jobs build
  .\scripts\scout-scan.ps1 -Label before            # reports in reports/scout/before/
  # ... fix (base image, dependencies), rebuild with TAG=0.1.1 ...
  .\scripts\scout-scan.ps1 -Label after -Tag 0.1.1 -CompareTo 0.1.0

.NOTES
  Requires Docker Desktop with Scout and "docker login". "local://" analyses the image built locally, without
  pushing it to a registry. For every image: SBOM, overview, CVE list (markdown + SARIF), base image
  recommendations and, with -CompareTo, the comparison with the previous tag.
#>
param(
    [string]$Label = "before",
    [string]$Tag = "0.1.0",
    [string]$CompareTo = "",
    [string[]]$Images = @("api", "retrain", "frontend")
)

$ErrorActionPreference = "Stop"
$out = Join-Path $PSScriptRoot "..\reports\scout\$Label"
New-Item -ItemType Directory -Force $out | Out-Null

foreach ($name in $Images) {
    $ref = "local://secure-cloud/${name}:$Tag"
    Write-Host "=== $ref ==="
    docker scout sbom $ref --format list --output (Join-Path $out "$name-sbom.txt")
    docker scout quickview $ref | Out-File -Encoding utf8 (Join-Path $out "$name-quickview.txt")
    docker scout cves $ref --format markdown --output (Join-Path $out "$name-cves.md")
    docker scout cves $ref --format sarif --output (Join-Path $out "$name-cves.sarif.json")
    docker scout cves $ref --only-severity critical,high --only-fixed | Out-File -Encoding utf8 (Join-Path $out "$name-fixable-high.txt")
    docker scout recommendations $ref | Out-File -Encoding utf8 (Join-Path $out "$name-recommendations.txt")
    if ($CompareTo) {
        docker scout compare $ref --to "local://secure-cloud/${name}:$CompareTo" | Out-File -Encoding utf8 (Join-Path $out "$name-compare-$CompareTo.txt")
    }
}
Write-Host "Reports in $((Resolve-Path $out).Path)"
