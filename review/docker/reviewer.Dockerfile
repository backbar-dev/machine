# The reviewer's image: the claude command and Python for the proof tool, and nothing else.
# Build:  docker build -f review/docker/reviewer.Dockerfile -t backbar-review-reviewer:1 review/docker
# The runner mounts review/ read-only at /opt/review, so no Machine code is baked in.
FROM node:22-bookworm-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070
ARG CLAUDE_CODE_VERSION=2.1.340
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && npm install --global --no-audit --no-fund "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}"
USER 65534:65534
