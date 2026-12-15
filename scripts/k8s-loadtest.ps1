<#
.SYNOPSIS
  Stress test of the cluster with wrk: predictions sent through the ingress controller, over HTTPS.

.EXAMPLE
  .\scripts\k8s-loadtest.ps1                                  # 5,000 requests per minute for 5 minutes (the SLA peak)
  .\scripts\k8s-loadtest.ps1 -Rpm 0 -Connections 50 -Duration 60s     # no pause: as fast as possible

.NOTES
  Asks for the password of an administrator, creates a temporary doctor and deactivates it at the end. The access token
  lasts 15 minutes: keep the duration below 14 minutes. The simulated assessments stay in patients_db.
#>
param(
    [int]$Rpm = 5000,
    [int]$Connections = 100,
    [string]$Duration = "300s",
    [string]$AdminUser = "admin"
)

$ErrorActionPreference = "Stop"
Push-Location (Join-Path $PSScriptRoot "..")
try {
    $name = "secure-cloud.localhost"
    $url = "https://${name}:30443"
    New-Item -ItemType Directory -Force .k8s-data/loadtest | Out-Null
    if (-not ($IsLinux -or $IsMacOS)) { $user = @() } else { $user = "--user", "$(id -u):$(id -g)" }

    if (-not $env:ADMIN_PASSWORD) {
        $secure = Read-Host "Password of $AdminUser" -AsSecureString
        $env:ADMIN_PASSWORD = [Net.NetworkCredential]::new("", $secure).Password
        $forget = $true
    }
    docker build --quiet --tag secure-cloud/wrk k8s/loadtest
    if ($LASTEXITCODE -ne 0) { throw "build of the wrk image failed" }

    # the client is a container on the network of the kind nodes: no port forwarding of Docker Desktop in the measure
    $node = docker inspect --format "{{.NetworkSettings.Networks.kind.IPAddress}}" secure-cloud-control-plane
    if ($LASTEXITCODE -ne 0) { throw "cluster not found: run scripts/k8s-up.ps1 first" }
    $image = kubectl --context kind-secure-cloud -n secure-cloud get cronjob retrain `
        -o "jsonpath={.spec.jobTemplate.spec.template.spec.containers[0].image}"
    $client = "--rm", "--network", "kind", "--add-host", "${name}:$node", "-v", "${PWD}/.k8s-data/loadtest:/work"
    $prepare = @("run") + $client + $user + @("-e", "ADMIN_PASSWORD", "-e", "ADMIN_USER=$AdminUser", "-e", "BASE_URL=$url",
        "-v", "${PWD}/secrets/tls.crt:/tls.crt:ro", "-v", "${PWD}/k8s/loadtest/prepare.py:/prepare.py:ro",
        "--entrypoint", "python", $image, "/prepare.py")

    & docker @prepare setup
    if ($LASTEXITCODE -ne 0) { throw "preparation of the test failed" }
    try {
        & docker run @client @user -e "TARGET_RPM=$Rpm" -e "CONNECTIONS=$Connections" `
            -v "${PWD}/k8s/loadtest/predict.lua:/predict.lua:ro" secure-cloud/wrk `
            --threads 4 --connections $Connections --duration $Duration --timeout 5s --script /predict.lua $url
    }
    finally {
        & docker @prepare cleanup
    }
    kubectl --context kind-secure-cloud -n secure-cloud get hpa api
}
finally {
    if ($forget) { Remove-Item Env:ADMIN_PASSWORD }
    Pop-Location
}
