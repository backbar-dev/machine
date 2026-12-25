#!/usr/bin/env bash
# Let the Docker daemon of a CI runner pull Docker Hub's images through a
# public pull-through mirror, because Docker Hub limits the pulls that runners
# make without an account. The daemon asks Docker Hub itself for an image that
# the mirror does not have, and an image pinned by digest stays pinned: the
# daemon checks the content against the digest wherever it came from.
#
# Every pull that the daemon makes is covered: docker pull, run and compose, and
# buildx with its default builder. A test that starts a daemon of its own in a
# container gives that daemon $DOCKER_HUB_MIRROR, which this script sets for the
# later steps. Not covered: a builder made with "docker buildx create", tools
# that ask a registry themselves, and registries other than Docker Hub.
#
# GitHub's runners come with a login for Docker Hub. The daemon would hand it to
# the mirror, which refuses it, so the login is removed.
#
# For CI runners only. A failure here never fails the job.
set -euo pipefail
if [[ "${GITHUB_ACTIONS:-}" != true || "${RUNNER_ENVIRONMENT:-}" != github-hosted ]]; then
  echo "ci-docker-mirror: this script changes the Docker daemon of a GitHub-hosted runner, and runs nowhere else." >&2
  exit 1
fi
mirror=https://mirror.gcr.io
file=/etc/docker/daemon.json

ready() {
  for _ in $(seq 30); do
    docker info >/dev/null 2>&1 && return 0
    sleep 1
  done
  return 1
}

old="$(sudo cat "$file" 2>/dev/null || true)"
if ! new="$(jq --arg m "$mirror" '. + {"registry-mirrors": [$m]}' <<<"${old:-"{}"}")"; then
  echo "::warning::$file could not be read as JSON, so this job pulls from Docker Hub directly."
  exit 0
fi
sudo mkdir -p /etc/docker
sudo tee "$file" <<<"$new" >/dev/null
if sudo systemctl restart docker && ready \
  && [[ "$(docker info --format '{{range .RegistryConfig.Mirrors}}{{println .}}{{end}}')" == *"$mirror"* ]]; then
  docker logout >/dev/null
  echo "DOCKER_HUB_MIRROR=$mirror" >>"$GITHUB_ENV"
  echo "The Docker daemon asks $mirror first for Docker Hub's images."
  exit 0
fi
echo "::warning::The Docker daemon did not take the mirror, so this job pulls from Docker Hub directly."
if [[ -n "$old" ]]; then sudo tee "$file" <<<"$old" >/dev/null; else sudo rm -f "$file"; fi
sudo systemctl reset-failed docker || true
sudo systemctl restart docker || true
ready || true
