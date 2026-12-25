# A machine of its own for test-data-updates.sh: Docker inside a container,
# and the programs vps-deployd calls on a server.
FROM docker:28-dind@sha256:2a232a42256f70d78e3cc5d2b5d6b3276710a0de0596c145f627ecfae90282ac
RUN apk add --no-cache python3 curl util-linux coreutils git \
 && ln -sf "$(command -v docker)" /usr/bin/docker
COPY . /e2e
