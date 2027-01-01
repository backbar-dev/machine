# A machine of its own for test-data-updates.sh: Docker inside a container,
# and the programs vps-deployd calls on a server.
FROM docker:29-dind@sha256:2e5afaf0dca61bfd7da2939d4d446772b9fdcd2f9da0d18a4613d4a454dfb30c
RUN apk add --no-cache python3 curl util-linux coreutils git \
 && ln -sf "$(command -v docker)" /usr/bin/docker
COPY . /e2e
