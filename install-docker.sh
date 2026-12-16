#!/usr/bin/env bash
# Bootstrap a fresh EC2 Ubuntu 24.04 amd64 instance.
set -euo pipefail
. /etc/os-release
[[ "$ID" = ubuntu && "$VERSION_ID" = "24.04" && "$(dpkg --print-architecture)" = amd64 ]] || { echo 'Use Ubuntu 24.04 x86_64.' >&2; exit 1; }
if command -v docker >/dev/null; then
    sudo docker compose version
    sudo docker info >/dev/null
    exit 0
fi
sudo apt-get update
sudo apt-get install -y ca-certificates curl openssl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<END
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $VERSION_CODENAME
Components: stable
Architectures: amd64
Signed-By: /etc/apt/keyrings/docker.asc
END
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo docker compose version
sudo docker info >/dev/null
