# The upstream 2.11.9 binary predates the Go 1.27.5 security fixes. Build
# the same standard modules and keep the upstream runtime and entry point.
# Return to the published image once it includes the fixes below.
FROM caddy:2.11.9-builder-alpine@sha256:9b3b78b3c3217d80a9c3b1ed0bef225f88a08b13b6ab49d2acb9c25236ce2d8b AS builder

WORKDIR /build
ENV GOTOOLCHAIN=local CGO_ENABLED=0 GOPROXY=https://proxy.golang.org
# Build the upstream main.go in its own module. Caddy reads its version
# from the dependency list and reports "unknown" when it is the main module.
RUN --mount=type=cache,target=/go/pkg/mod \
    --mount=type=cache,target=/root/.cache/go-build \
    go mod init prtg-nats/proxy \
    && go mod edit \
        -require=github.com/caddyserver/caddy/v2@${CADDY_VERSION} \
        -require=golang.org/x/net@v0.64.0 \
        -require=github.com/klauspost/compress@v1.20.2 \
    && go mod download github.com/caddyserver/caddy/v2 \
    && cp "$(go list -m -f '{{.Dir}}' github.com/caddyserver/caddy/v2)/cmd/caddy/main.go" . \
    && go build -mod=mod -trimpath -tags=nobadger,nomysql,nopgx \
        -ldflags="-s -w" -o /build/caddy .

FROM caddy:2.11.9-alpine@sha256:0bbb055bda6793c999bde78b1b5ce3e89f829fb031af2cf50056ea1246559fee
# The floor is not redundant: a cached layer from before a fix looks unchanged
# to the builder, and raising the number is what makes it run again.
RUN apk upgrade --no-cache \
    && apk add --no-cache "busybox>=1.37.0-r35" "ssl_client>=1.37.0-r35"
COPY --from=builder /build/caddy /usr/bin/caddy
RUN setcap cap_net_bind_service=+p /usr/bin/caddy \
    && test "$(caddy version | cut -d ' ' -f 1)" = "$CADDY_VERSION"
