# MinIO's ready-made images and binaries were withdrawn, so this builds the
# server from the last official source tag. It is only used on this machine.
FROM golang:1.25-alpine AS build
ENV CGO_ENABLED=0 GOFLAGS=-p=4
RUN go install -trimpath -ldflags "-s -w" github.com/minio/minio@RELEASE.2025-10-15T17-29-55Z

FROM alpine:3.22
RUN apk add --no-cache curl ca-certificates && adduser -D -u 10001 minio && mkdir /data && chown minio /data
COPY --from=build /go/bin/minio /usr/local/bin/minio
USER minio
VOLUME /data
EXPOSE 9000 9001
ENTRYPOINT ["minio"]
CMD ["server", "/data", "--console-address", ":9001"]
