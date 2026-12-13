#!/usr/bin/env bash
# provenance.sh: what this run measured, as plain text on stdout.
echo "date: $(date -u +%FT%TZ)"; echo "kernel: $(uname -r)"; echo "cpu: $(grep -m1 'model name' /proc/cpuinfo)"; echo "vcpus: $(nproc)"; free -m | sed -n 2p
echo "docker: $(docker version -f '{{.Server.Version}}')  compose: $(docker compose version --short)"
cat /etc/docker/daemon.json
echo "--- images (id, repo digests)"
for i in interlock:bench interlock:prof echo:bench starterapp:bench authdummy:bench caddy:2.11.9-alpine nginx:1.27-alpine gcr.io/distroless/static-debian12:nonroot; do
  docker image inspect -f '{{.RepoTags}} {{.Id}} {{.RepoDigests}}' "$i" 2>/dev/null
done
echo "--- caddy: $(docker exec bench-caddy-1 caddy version 2>/dev/null)"
echo "--- sha256 of tools and the rendered bundle"
sha256sum /srv/out/echo /srv/out/authdummy /srv/out/wfload /srv/out/seedsessions /srv/out/starterseed /srv/bench/.generated/caddy/apps.caddy.full /srv/bench/Caddyfile /srv/bench/docker-compose.yml /srv/bench/apps/*/docker-compose.yml /srv/out/tools/* 2>/dev/null
echo "--- slices"; systemctl show vps-noswap-front.slice -p CPUWeight; iptables -S VPS-SCAFFOLD-DOCKER-USER
