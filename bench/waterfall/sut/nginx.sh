#!/usr/bin/env bash
# nginx.sh [log]: the diagnostic control. The same forward-auth arrangement
# as the dummy stage, with nginx (auth_request) in Caddy's place: TLS, the
# four security headers, gzip, the dummy auth handler and the minimal Go
# server upstream, with keep-alive pools to both. "log" adds a JSON access
# log to a file. Run as root after setup.sh; replaces whatever the stack is
# running. The proxy appears as "caddy", the gateway as "auth" and the app as
# "app" in the counters (snap.py).
set -euo pipefail
cd /srv/bench
docker compose down --remove-orphans -t 5 >/dev/null 2>&1 || true
docker rm -f wf-nginx wf-auth wf-app >/dev/null 2>&1 || true
docker network inspect wfnet >/dev/null 2>&1 || docker network create wfnet >/dev/null
mkdir -p /srv/out/nginx; cd /srv/out/nginx
[[ -f key.pem ]] || openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -keyout key.pem -out cert.pem -days 2 -subj /CN=starter.bench.test 2>/dev/null
LOGLINE="access_log off;"
if [[ ${1:-} == log ]]; then
  # shellcheck disable=SC2016  # nginx variables, not shell
  LOGLINE='log_format j escape=json "{\"ts\":\"$time_iso8601\",\"remote\":\"$remote_addr\",\"method\":\"$request_method\",\"host\":\"$host\",\"uri\":\"$request_uri\",\"status\":$status,\"bytes\":$body_bytes_sent,\"ms\":\"$request_time\",\"user\":\"$upstream_http_remote_user\",\"ua\":\"$http_user_agent\",\"referer\":\"$http_referer\"}"; access_log /var/log/nginx/access.log j;'
fi
cat > nginx.conf <<CONF
worker_processes 1;
pid /tmp/nginx.pid;
events { worker_connections 4096; }
http {
  $LOGLINE
  upstream auth { server wf-auth:8080; keepalive 64; }
  upstream app { server wf-app:8080; keepalive 64; }
  gzip on; gzip_min_length 512; gzip_types text/html;
  server {
    listen 443 ssl;
    ssl_certificate /etc/nginx/cert.pem; ssl_certificate_key /etc/nginx/key.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    add_header X-Content-Type-Options nosniff always;
    add_header Referrer-Policy strict-origin-when-cross-origin always;
    add_header X-Frame-Options DENY always;
    location = /_auth {
      internal;
      proxy_pass http://auth/verify;
      proxy_http_version 1.1; proxy_set_header Connection "";
      proxy_pass_request_body off; proxy_set_header Content-Length "";
      proxy_set_header X-Auth-App starterapp; proxy_set_header X-Auth-Role user;
    }
    location / {
      auth_request /_auth;
      auth_request_set \$ru \$upstream_http_remote_user;
      auth_request_set \$re \$upstream_http_remote_email;
      auth_request_set \$rr \$upstream_http_remote_roles;
      proxy_set_header Remote-User \$ru; proxy_set_header Remote-Email \$re; proxy_set_header Remote-Roles \$rr;
      proxy_pass http://app;
      proxy_http_version 1.1; proxy_set_header Connection "";
    }
  }
}
CONF
common=(--network wfnet --cgroup-parent vps-noswap-front.slice --security-opt no-new-privileges:true)
docker run -d --name wf-auth "${common[@]}" --user 65532:65532 --cap-drop ALL --read-only -e ASSERT_BYTES=330 authdummy:bench >/dev/null
docker run -d --name wf-app "${common[@]}" --user 65532:65532 --cap-drop ALL --read-only echo:bench >/dev/null
docker run -d --name wf-nginx "${common[@]}" -p 443:443 -v /srv/out/nginx/nginx.conf:/etc/nginx/nginx.conf:ro \
  -v /srv/out/nginx/cert.pem:/etc/nginx/cert.pem:ro -v /srv/out/nginx/key.pem:/etc/nginx/key.pem:ro nginx:1.27-alpine >/dev/null
sleep 4
docker ps --format '{{.Names}} {{.Status}} {{.Image}}'
