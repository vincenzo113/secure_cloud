<#
.SYNOPSIS
  Creates the local Kubernetes cluster (kind) and deploys the whole platform. Can be run again at any time: it
  updates what changed and keeps the data.

.EXAMPLE
  docker buildx bake -f docker-bake.hcl --load
  .\scripts\k8s-up.ps1

.NOTES
  Requires Docker Desktop, kubectl (included in Docker Desktop) and kind (winget install Kubernetes.kind).
  The image tags are the ones in k8s/app/kustomization.yaml and k8s/bootstrap/kustomization.yaml.
  Every command names the context kind-secure-cloud: no other cluster of the kubeconfig is ever touched.
#>
param(
    [string]$KindConfig = "k8s/kind-cluster.yaml"
)

$ErrorActionPreference = "Stop"
$cluster = "secure-cloud"
$ns = "secure-cloud"

function Assert-Ok([string]$What) {
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE)" }
}
function Kube {
    & kubectl --context "kind-$cluster" @args
    Assert-Ok "kubectl $($args -join ' ')"
}

Push-Location (Join-Path $PSScriptRoot "..")        # kind resolves the relative hostPath from here
try {
    foreach ($tool in "docker", "kubectl", "kind") {
        if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool is not installed" }
    }
    New-Item -ItemType Directory -Force secrets, .k8s-data/models | Out-Null

    Write-Host "== cluster =="
    if ((& kind get clusters) -notcontains $cluster) {
        kind create cluster --config $KindConfig --wait 180s
        Assert-Ok "kind create cluster"
    }
    # uid of the application containers; on Docker Desktop for Windows the folder is already writable by everyone
    docker exec "$cluster-worker" sh -c "chown 10001:10001 /mnt/models && chmod 755 /mnt/models || true"

    Write-Host "== images =="
    $rendered = (Kube kustomize k8s/app) + (Kube kustomize k8s/bootstrap)
    $images = $rendered | Select-String "image: (secure-cloud/\S+)" |
        ForEach-Object { $_.Matches[0].Groups[1].Value } | Sort-Object -Unique
    $arch = docker version --format "{{.Server.Arch}}"
    $workers = (kind get nodes --name $cluster | Where-Object { $_ -notlike "*control-plane*" }) -join ","
    $archive = Join-Path ([IO.Path]::GetTempPath()) "secure-cloud-images.tar"
    foreach ($image in $images) {
        Write-Host $image
        # one platform only: "kind load docker-image" fails on the multi-platform images built by bake
        docker save --platform "linux/$arch" --output $archive $image
        Assert-Ok "docker save $image (built with 'docker buildx bake -f docker-bake.hcl --load'?)"
        kind load image-archive $archive --name $cluster --nodes $workers
        Assert-Ok "kind load $image"
        Remove-Item $archive
    }

    Write-Host "== network policy engine =="
    Kube apply -k k8s/network-policy-engine
    Kube -n kube-system rollout status daemonset/kube-router --timeout=300s

    Write-Host "== ingress controller and metrics server =="
    Kube apply --server-side -k k8s/ingress-controller
    Kube wait --for=condition=Established crd/virtualservers.k8s.nginx.org crd/policies.k8s.nginx.org --timeout=60s
    Kube apply -k k8s/metrics-server

    Write-Host "== secrets =="
    Kube apply -f k8s/app/namespace.yaml
    $apiImage = $images | Where-Object { $_ -like "secure-cloud/api:*" }
    $user = @()
    if ($IsLinux -or $IsMacOS) { $user = "--user", "$(id -u):$(id -g)" }      # owner of the generated files
    $manifest = docker run --rm @user --network none -v "${PWD}/secrets:/secrets" `
        -v "${PWD}/k8s/make_secrets.py:/make_secrets.py:ro" $apiImage python /make_secrets.py
    Assert-Ok "make_secrets.py"
    $manifest | kubectl --context "kind-$cluster" apply -f -
    Assert-Ok "kubectl apply (secrets)"

    Write-Host "== application =="
    Kube apply -k k8s/app
    Kube -n $ns rollout status statefulset/db --timeout=300s

    Write-Host "== database setup, migrations, model v1 =="
    Kube -n $ns delete job bootstrap --ignore-not-found
    Kube apply -k k8s/bootstrap
    do {                           # "kubectl wait" accepts one condition: it would not notice a failed job
        Start-Sleep -Seconds 3
        $state = Kube -n $ns get job bootstrap -o "jsonpath={.status.conditions[?(@.status=='True')].type}"
    } until ($state -match "Complete|Failed")
    if ($state -match "Failed") {
        kubectl --context "kind-$cluster" -n $ns logs job/bootstrap --all-containers --prefix --tail=20
        throw "database setup failed (log above)"
    }

    # first start: the replicas were waiting for the model and the databases, restart them without the crash back-off
    if (-not (Kube -n $ns get deployment api -o "jsonpath={.status.availableReplicas}")) {
        Kube -n $ns delete pod -l app=api
    }
    Kube -n $ns rollout status deployment/api --timeout=300s
    Kube -n $ns rollout status deployment/frontend --timeout=300s
    Kube -n $ns rollout status deployment/polling-agent --timeout=300s
    Kube -n nginx-ingress rollout status deployment/nginx-ingress --timeout=300s
    # a NetworkPolicy without an engine that applies it is ignored silently: check that a forbidden flow is blocked
    $probe = "import socket,sys; s=socket.socket(); s.settimeout(3); sys.exit(0 if s.connect_ex(('frontend',8080)) else 1)"
    kubectl --context "kind-$cluster" -n $ns exec deployment/api -- python -c $probe
    if ($LASTEXITCODE -ne 0) { throw "the NetworkPolicies are not enforced: api can reach frontend:8080" }
    Write-Host "NetworkPolicies enforced"

    Kube -n $ns get pods -o wide
    Write-Host "Ready: https://secure-cloud.localhost (self-signed certificate)"
}
finally {
    Pop-Location
}
