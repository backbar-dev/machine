# The end-to-end rig's records app (deployd/e2e). SCHEMA picks the
# migrations the image runs (v1, v2a, v2b); RELEASE_ID is what X-Release
# reports, so the rig can tell builds apart.
FROM golang:1.27.5-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS build
ARG SCHEMA=v1
ARG RELEASE_ID=dev
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -ldflags "-s -w -X main.schema=${SCHEMA} -X github.com/backbar-dev/circuit/release.ID=${RELEASE_ID}" -o /out/app . \
 && mkdir -p /out/data

FROM scratch
COPY --from=build /out/app /app
COPY --from=build --chown=65532:65532 /out/data /data
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["/app"]
