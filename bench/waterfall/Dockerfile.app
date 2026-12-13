# The waterfall's app images: a prebuilt static binary on the production
# runtime base (distroless static, nonroot), as the apps' own Dockerfiles do.
FROM gcr.io/distroless/static-debian12:nonroot@sha256:afa5c872c891853ca7fcf1f12c3edb23f7eeef36189728842dd51042ff57f7ab
ARG BIN
COPY --chown=65532:65532 ${BIN} /app
COPY --chown=65532:65532 zoneinfo.zip /zoneinfo.zip
ENV ZONEINFO=/zoneinfo.zip TZ=UTC LISTEN_ADDR=:8080 SQLITE_PATH=/data/app.db SNAPSHOT_PATH=/data/snapshot/app.db
USER nonroot:nonroot
ENTRYPOINT ["/app"]
