# Multi-platform build of the three images (linux/amd64 + linux/arm64) with docker buildx bake.
#
#   docker buildx bake --load                          # both platforms into the local image store (containerd)
#   docker buildx bake --set "*.platform=linux/arm64" --load      # a single platform
#   $env:REGISTRY="docker.io/<user>/"; docker buildx bake --push  # push the multi-platform manifest to a registry
#
# Same tags as compose.yaml (secure-cloud/<name>:${TAG}): "docker compose up" uses the images built here.
# arm64 on an amd64 PC is built through QEMU emulation (Docker Desktop): slower, but nothing is compiled
# (wheels only), so it takes a few minutes. Instructions: backend/docs/RUNBOOK.md §11.

variable "TAG" {
  default = "0.1.0"
}

# registry prefix with the trailing slash, e.g. "docker.io/<user>/" or "ghcr.io/<org>/"; empty = local only
variable "REGISTRY" {
  default = ""
}

variable "PLATFORMS" {
  default = "linux/amd64,linux/arm64"
}

group "default" {
  targets = ["api", "retrain", "frontend"]
}

target "_common" {
  context   = "."
  platforms = split(",", PLATFORMS)
  # SBOM and provenance attached to the image: Docker Scout reads them instead of re-indexing the layers
  attest = [
    "type=sbom",
    "type=provenance,mode=max",
  ]
}

target "api" {
  inherits   = ["_common"]
  dockerfile = "backend/Dockerfile"
  tags       = ["${REGISTRY}secure-cloud/api:${TAG}"]
}

target "retrain" {
  inherits   = ["_common"]
  dockerfile = "backend/Dockerfile.retrain"
  tags       = ["${REGISTRY}secure-cloud/retrain:${TAG}"]
}

target "frontend" {
  inherits   = ["_common"]
  dockerfile = "frontend/Dockerfile"
  tags       = ["${REGISTRY}secure-cloud/frontend:${TAG}"]
}
