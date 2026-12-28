# For scripts/tests/test_demo_reset_live.py: the fixture app, and the "host"
# that runs vps-demo-reset against the computer's own Docker. BASE is the Caddy
# image that this repo pins.
ARG BASE
FROM ${BASE}
RUN apk add --no-cache python3 py3-yaml docker-cli docker-cli-compose && rm -rf /data
COPY app.py /app
ENV SQLITE_PATH=/data/app.db
USER 65532:65532
ENTRYPOINT ["/app"]
CMD []
