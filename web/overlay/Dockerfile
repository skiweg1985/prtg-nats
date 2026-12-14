# The overlay hub: one WireGuard interface in the host's network namespace.
#
# Nothing in here is specific to this installation - the key and the peer list
# are rendered into the runtime volume and mounted read-only. Rebuilding the
# image therefore never touches a tunnel, and the container can be replaced
# while the probes keep their handshakes.

FROM alpine:3.21

# The Alpine base trails its own security fixes until the next point image;
# upgrading at build time takes them now.
RUN apk upgrade --no-cache

# bash because wg-quick is a bash script, iproute2 because it uses "ip" for
# every address and route it installs, iptables for the forwarding to the
# PRTG core. Both backends: the rules have to sit beside Docker's, which is
# nf_tables on current hosts and legacy on older ones.
RUN apk add --no-cache bash iproute2 iptables iptables-legacy wireguard-tools

COPY web/overlay/entrypoint.sh /usr/local/bin/prtg-nats-overlay
RUN chmod 0755 /usr/local/bin/prtg-nats-overlay

ENTRYPOINT ["/usr/local/bin/prtg-nats-overlay"]
