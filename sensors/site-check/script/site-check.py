#!/usr/bin/env python3
"""One Script v2 run per site. Keep direct IP tests independent of DNS."""

import argparse
import concurrent.futures
import errno
import ipaddress
import json
import os
import re
import runpy
import shlex
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

PROFILES = Path("/etc/prtg-nats/sensors/site-check/profiles")
LOG_CLIENT = "/usr/local/lib/prtg-nats/sensor_log.py"
SCOPES = ("LAN", "Internal", "Internet")
LIMITS = {
    "LAN_PING": 20,
    "INTERNAL_PING": 100,
    "INTERNET_PING": 150,
    "LAN_TCP": 100,
    "INTERNAL_TCP": 300,
    "INTERNET_TCP": 500,
    "LAN_LOSS": 40,
    "INTERNAL_LOSS": 40,
    "INTERNET_LOSS": 40,
    "INTERNAL_DNS": 500,
    "INTERNET_DNS": 500,
    "INTERNAL_HTTPS": 2000,
    "INTERNET_HTTPS": 2000,
}
SKIP, OK, WARN, DOWN = range(4)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("Check the site-check parameters.")


def setup():
    parser = Parser(add_help=False, allow_abbrev=False)
    parser.add_argument(
        "--profile", default="default", help="Site profile on the probe."
    )
    parser.add_argument(
        "--warn",
        action="append",
        default=[],
        help="Override a warning limit, e.g. INTERNAL_TCP=250. Zero disables it.",
    )
    parser.add_argument(
        "--lan-tcp",
        dest="tcp_target",
        metavar="IPV4:PORT",
        help="Override the LAN TCP target of the profile, e.g. 192.0.2.10:443. "
        "Needs an IPv4 address and a port.",
    )
    parser.add_argument(
        "--self-check", action="store_true", help="Verify local prerequisites."
    )
    return parser.parse_args(
        sys.argv[1:]
        if len(sys.argv) > 1 or sys.stdin.isatty()
        else shlex.split(sys.stdin.read())
    )


def configuration(args):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.profile):
        raise ValueError("Invalid profile name.")
    path = PROFILES / (args.profile + ".env")
    if not path.is_file():
        raise ValueError("Deploy the site-check profile first.")
    cfg = dict(
        line.split("=", 1)
        for line in path.read_text().splitlines()
        if "=" in line and not line.startswith("#")
    )
    for override in args.warn:
        key, _, value = override.partition("=")
        if key not in LIMITS:
            raise ValueError("Unknown warning limit.")
        cfg["WARN_" + key] = value
    for key, default in LIMITS.items():
        value = int(cfg.get("WARN_" + key, default))
        if not 0 <= value <= (100 if key.endswith("_LOSS") else 60000):
            raise ValueError("Invalid limit: " + key)
        cfg["WARN_" + key] = value
    for key, default in [
        ("NETWORK_TIMEOUT", 2),
        ("DNS_TIMEOUT", 3),
        ("HTTPS_TIMEOUT", 8),
    ]:
        cfg[key] = int(cfg.get(key, default))
        if not 1 <= cfg[key] <= (10 if key == "NETWORK_TIMEOUT" else 30):
            raise ValueError("Invalid timeout: " + key)
    if args.tcp_target is not None:
        match = re.fullmatch(r"([0-9.]+):([0-9]{1,5})", args.tcp_target)
        if not match:
            raise ValueError("--lan-tcp needs an IPv4 address and a port.")
        cfg["LAN_TCP_TARGET"] = "custom"
        cfg["LAN_TCP_IP"], cfg["LAN_TCP_PORT"] = match.groups()
    mode = cfg.setdefault("LAN_TCP_TARGET", "gateway")
    if mode not in {"gateway", "dns", "custom"}:
        raise ValueError("Invalid LAN_TCP_TARGET.")
    if cfg.setdefault("LAN_TCP_MISSING", "skip") not in {"skip", "warn"}:
        raise ValueError("Invalid LAN_TCP_MISSING.")
    # Few gateways offer a service, so there any sign of life is enough. Someone
    # who names a target wants to know whether that service answers.
    service = cfg.setdefault(
        "LAN_TCP_SERVICE", "optional" if mode == "gateway" else "required"
    )
    if service not in {"optional", "required"}:
        raise ValueError("Invalid LAN_TCP_SERVICE.")
    port = cfg.get("LAN_TCP_PORT", "53" if mode == "dns" else "443")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError("LAN_TCP_PORT must be between 1 and 65535.")
    cfg["LAN_TCP_PORT"] = int(port)
    if mode == "custom":
        try:
            ip = ipaddress.IPv4Address(cfg.get("LAN_TCP_IP", ""))
        except ValueError:
            raise ValueError("LAN_TCP_IP must be an IPv4 address.") from None
        if ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
            raise ValueError("Invalid LAN_TCP_IP.")
    for scope in SCOPES[1:]:
        prefix = scope.upper() + "_"
        for suffix in ("PRIMARY", "SECONDARY"):
            key = prefix + suffix
            host, _, port = cfg[key].rpartition(":")
            address = ipaddress.ip_address(host.strip("[]"))
            if (
                not 1 <= int(port) <= 65535
                or address.is_multicast
                or address.is_unspecified
            ):
                raise ValueError("Invalid target: " + key)
            cfg[key] = (str(address), int(port))
        if cfg[prefix + "PRIMARY"][0] == cfg[prefix + "SECONDARY"][0]:
            raise ValueError("Choose independent targets for " + scope)
        url = urlsplit(cfg[prefix + "URL"])
        schemes = {"http", "https"} if scope == "Internal" else {"https"}
        if (
            url.scheme not in schemes
            or not url.hostname
            or url.username is not None
        ):
            raise ValueError(
                f"Expected an {'HTTP or ' * (scope == 'Internal')}HTTPS URL "
                f"without credentials for {scope}."
            )
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", cfg[prefix + "NAME"]):
            raise ValueError("Invalid DNS name for " + scope)
        cfg.setdefault(prefix + "STATUS", "200")
        if not re.fullmatch("[1-5][0-9]{2}", cfg[prefix + "STATUS"]):
            raise ValueError("Invalid HTTP status for " + scope)
        if cfg.get(prefix + "SKIP_TLS_VERIFY", "false") not in {"true", "false"}:
            raise ValueError("Expected true or false for " + prefix + "SKIP_TLS_VERIFY")
    return cfg


def web_protocol(cfg, scope):
    scheme = urlsplit(cfg[scope.upper() + "_URL"]).scheme
    return "HTTP" if scheme == "http" else "HTTPS"


def skips_verification(cfg, scope):
    # Plain HTTP has no certificate, so a leftover switch means nothing there.
    return (
        web_protocol(cfg, scope) == "HTTPS"
        and cfg.get(scope.upper() + "_SKIP_TLS_VERIFY") == "true"
    )


def detect_targets(routes, resolvers, cfg):
    # /proc/net/route is available even when systemd denies AF_NETLINK.
    def address(text):
        return int.from_bytes(bytes.fromhex(text), sys.byteorder)

    rows = [line.split() for line in routes.splitlines()[1:]]
    rows = [r for r in rows if len(r) >= 8 and int(r[3], 16) & 1]
    defaults = [r for r in rows if address(r[7]) == 0 and address(r[2])]
    route = min(defaults, key=lambda r: int(r[6]), default=None)
    gateway = str(ipaddress.IPv4Address(address(route[2]))) if route else None
    port = cfg["LAN_TCP_PORT"]
    if cfg["LAN_TCP_TARGET"] == "custom":
        return gateway, (cfg["LAN_TCP_IP"], port)
    if not route:
        return None, None
    if cfg["LAN_TCP_TARGET"] == "gateway":
        return gateway, (gateway, port)

    for text in re.findall(r"^\s*nameserver\s+(\S+)", resolvers, re.M):
        try:
            ip = ipaddress.IPv4Address(text)
        except ValueError:
            continue
        if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
            continue
        matches = [r for r in rows if int(ip) & address(r[7]) == address(r[1])]
        best = min(matches, key=lambda r: (-address(r[7]), int(r[6])))
        if best[0] == route[0] and not address(best[2]) and address(best[7]):
            return gateway, (text, port)
    return gateway, None


def helper(job, timeout):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect("/run/prtg-sensor-site-check.sock")
        conn.sendall(json.dumps(job).encode())
        conn.shutdown(socket.SHUT_WR)
        with conn.makefile("rb") as reply:
            result = json.load(reply)
    if result.get("result") != "ok":
        raise ValueError("ICMP helper: " + result.get("code", "failed"))
    return {item["name"]: item for item in result["targets"]}


def tcp(endpoint, timeout):
    start = time.monotonic()
    with socket.create_connection(endpoint, timeout):
        return (time.monotonic() - start) * 1000


def lenient_tcp(endpoint, timeout):
    """Time a connection where a refusal is an answer as good as any."""
    start = time.monotonic()
    try:
        return tcp(endpoint, timeout), False
    except ConnectionRefusedError:
        return (time.monotonic() - start) * 1000, True


def dns(name, timeout):
    # A process deadline also bounds a stalled NSS resolver.
    start = time.monotonic()
    subprocess.run(
        ["getent", "ahosts", name], timeout=timeout, check=True, capture_output=True
    )
    return (time.monotonic() - start) * 1000


def https(url, timeout, *, skip_verify=False):
    plain = urlsplit(url).scheme == "http"
    result = subprocess.run(
        [
            "curl",
            "-q",
            "--globoff",
            "--silent",
            "--show-error",
            *(["--insecure"] if skip_verify else []),
            "--proto",
            "=http" if plain else "=https",
            "--max-time",
            str(timeout),
            "--output",
            os.devnull,
            "--write-out",
            "%{http_code} %{time_starttransfer} "
            + ("%{time_connect}" if plain else "%{time_appconnect}"),
            "--url",
            url,
        ],
        timeout=timeout + 1,
        check=True,
        capture_output=True,
        text=True,
        errors="replace",
        env={**os.environ, "LC_ALL": "C"},
    )
    status, elapsed, connected = result.stdout.split()
    return {
        "status": status,
        "ms": float(elapsed) * 1000,
        "connected_ms": float(connected) * 1000,
    }


def https_failure(error, protocol="HTTPS"):
    # curl may echo URLs and server-supplied data. Only fixed messages may
    # leave the probe, even for an unfamiliar TLS backend or error code.
    if error.returncode in (51, 60):
        detail = str(error.stderr or "").lower()
        if "certificate has expired" in detail or "certificate expired" in detail:
            return "TLS certificate has expired"
        if "not yet valid" in detail:
            return "TLS certificate is not yet valid. Check the probe clock"
        mismatch = ("does not match", "no alternative certificate", "hostname mismatch")
        if any(phrase in detail for phrase in mismatch):
            return "TLS certificate does not match the hostname in the URL"
        if "self-signed" in detail or "self signed" in detail:
            return "Self-signed TLS certificate is not trusted by the probe"
        if "issuer certificate" in detail or "unable to verify the first" in detail:
            return (
                "TLS issuer not found. Check the server's certificate chain "
                "and the probe's trusted CAs"
            )
        return (
            "TLS certificate verification failed. "
            "Check the issuer, hostname and validity dates"
        )
    return {
        3: f"Invalid {protocol} URL",
        5: "Could not resolve the proxy name",
        6: f"Could not resolve the {protocol} hostname",
        7: f"Could not connect to the {protocol} server",
        28: f"{protocol} request timed out",
        35: "TLS handshake failed",
        52: "Server closed the connection without an HTTP response",
        56: "Connection lost while receiving the response",
        77: "Could not read the probe's trusted CA certificates",
    }.get(
        error.returncode, f"{protocol} request failed (curl error {error.returncode})"
    )


def failure_reason(name, error):
    if isinstance(error, (TimeoutError, socket.timeout, subprocess.TimeoutExpired)):
        return "Timed out"
    if name == "ping":
        return "Cannot run ping. Check the probe's ICMP helper"
    if name == "Pi":
        return "Could not read probe health"
    if name.endswith(" DNS"):
        if isinstance(error, FileNotFoundError):
            return "The probe needs getent for DNS checks"
        return "The probe could not resolve the configured name"
    if name.endswith((" HTTPS", " HTTP")):
        protocol = name.rpartition(" ")[2]
        if isinstance(error, FileNotFoundError):
            return f"The probe needs curl for {protocol} checks"
        if isinstance(error, subprocess.CalledProcessError):
            return https_failure(error, protocol)
        return f"Could not obtain an {protocol} measurement"
    if isinstance(error, ConnectionRefusedError):
        return "Connection refused"
    if isinstance(error, OSError) and error.errno in (
        errno.ENETUNREACH,
        errno.EHOSTUNREACH,
    ):
        return "Network or host unreachable"
    return "TCP connection failed"


def optional_text(path):
    try:
        return Path(path).read_text()
    except OSError:
        return ""


def health():
    temp = optional_text("/sys/class/thermal/thermal_zone0/temp").strip()
    ram = re.search(r"MemAvailable:\s+(\d+)", optional_text("/proc/meminfo"))
    result = {
        "temp": int(temp) / 1000 if temp.isdigit() else None,
        "load": os.getloadavg()[0],
        "ram": int(ram[1]) / 1024 if ram else None,
    }
    if shutil.which("vcgencmd"):
        try:
            flags = subprocess.check_output(
                ["vcgencmd", "get_throttled"],
                timeout=1,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            result["flags"] = int(flags.partition("=")[2], 16)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return result


def measure(cfg):
    gateway, local = detect_targets(
        optional_text("/proc/net/route"),
        optional_text("/etc/resolv.conf") if cfg["LAN_TCP_TARGET"] == "dns" else "",
        cfg,
    )
    endpoints = {"LAN": local} if local else {}
    hosts = {"LAN": gateway} if gateway else {}
    for scope in SCOPES[1:]:
        for suffix, key in [("", "PRIMARY"), (" backup", "SECONDARY")]:
            endpoint = cfg[scope.upper() + "_" + key]
            endpoints[scope + suffix] = endpoint
            hosts[scope + suffix] = endpoint[0]
    optional = cfg["LAN_TCP_SERVICE"] == "optional"
    timeout = cfg["NETWORK_TIMEOUT"]
    targets = [
        {"name": name, "host": host, "mode": "icmp", "port": 0}
        for name, host in hosts.items()
    ]
    job = dict(
        action="measure",
        packets=5,
        interval_ms=200,
        timeout_ms=1000 * timeout,
        targets=targets,
    )
    data = {"errors": []}
    if local:
        data["LAN TCP target"] = f"{local[0]}:{local[1]}"
    else:
        data["LAN TCP skipped"] = (
            "No IPv4 DNS server found on the gateway's LAN"
            if gateway else "No IPv4 default gateway found"
        )
    with concurrent.futures.ThreadPoolExecutor(max_workers=11) as pool:
        tasks = {
            "ping": pool.submit(helper, job, timeout + 15),
            "Pi": pool.submit(health),
        }
        for name, endpoint in endpoints.items():
            connect = lenient_tcp if optional and name == "LAN" else tcp
            tasks[name + " TCP"] = pool.submit(connect, endpoint, timeout)
        for scope in SCOPES[1:]:
            prefix = scope.upper() + "_"
            tasks[scope + " DNS"] = pool.submit(
                dns, cfg[prefix + "NAME"], cfg["DNS_TIMEOUT"]
            )
            tasks[scope + " HTTPS"] = pool.submit(
                https,
                cfg[prefix + "URL"],
                cfg["HTTPS_TIMEOUT"],
                skip_verify=skips_verification(cfg, scope),
            )
        for name, task in tasks.items():
            try:
                data[name] = task.result()
                if optional and name == "LAN TCP":
                    data[name], refused = data[name]
                    if refused:
                        data["LAN TCP note"] = (
                            "Connection refused, counted as an answer "
                            f"({data['LAN TCP target']})"
                        )
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                data[name] = None
                # The log keeps its "HTTPS" key and PRTG its channel name, so
                # only the message names the protocol that was really used.
                label = name
                if name.endswith(" HTTPS"):
                    scope = name.partition(" ")[0]
                    label = f"{scope} {web_protocol(cfg, scope)}"
                reason = failure_reason(label, error)
                if name == "LAN TCP":
                    reason += f" ({data['LAN TCP target']})"
                    # Ping is the first task, so its result is already in.
                    lan = (data["ping"] or {}).get("LAN", {})
                    if optional and lan.get("reachable"):
                        data["LAN TCP note"] = reason + ". The gateway answers ping"
                        continue
                data["errors"].append(label + ": " + reason)
    return data


def present(cfg, data):
    channels = []
    notes = list(data["errors"])

    def status(identifier, name, state):
        channels.append(
            dict(
                id=identifier,
                name=name + " Status",
                value=state,
                type="lookup",
                lookup_name="prtg.sitecheck.status",
            )
        )

    def number(identifier, name, value, unit="ms"):
        # A fixed sentinel preserves channel IDs without inventing a fast reply.
        channels.append(
            dict(
                id=identifier,
                name=name,
                value=-1 if value is None else round(value, 3),
                type="float",
                kind="custom",
                display_unit=unit,
            )
        )

    def slow(scope, metric, value, target=None):
        limit = cfg["WARN_" + scope.upper() + "_" + metric]
        if limit and value is not None and value >= limit:
            unit = "%" if metric == "LOSS" else " ms"
            label = web_protocol(cfg, scope) if metric == "HTTPS" else metric
            notes.append(
                f"{target or scope} {label}: {value:.1f}{unit} (limit {limit}{unit})"
            )
            return True
        return False

    ping = data["ping"] or {}
    for i, scope in enumerate(SCOPES):
        base = 10 + i * 4
        names = [scope] if not i else [scope, scope + " backup"]
        primary = ping.get(scope, {})
        state = OK
        if scope == "LAN" and "LAN TCP skipped" in data:
            if cfg["LAN_TCP_MISSING"] == "warn":
                state = WARN
                notes.append("LAN TCP skipped. " + data["LAN TCP skipped"])
            elif not primary:
                state = SKIP if data["ping"] is not None else WARN
                notes.append("LAN: no local test available")
        for name in names:
            reply = ping.get(name, {})
            if not reply and i:
                state = WARN
            if reply and not reply.get("reachable"):
                notes.append(name + ": no ping reply")
                state = WARN
            if slow(scope, "LOSS", reply.get("loss_percent"), name) or slow(
                scope, "PING", reply.get("rtt_avg_ms"), name
            ):
                state = WARN
            if name + " TCP" in data:
                elapsed = data[name + " TCP"]
                silent = elapsed is None and not (
                    scope == "LAN" and "LAN TCP note" in data
                )
                if silent or slow(scope, "TCP", elapsed, name):
                    state = WARN
        if i and all(data[name + " TCP"] is None for name in names):
            state = DOWN
            notes.insert(0, scope + ": both TCP connections failed")
        status(base, scope, state)
        number(base + 1, scope + " Ping", primary.get("rtt_avg_ms"))
        number(base + 2, scope + " Loss", primary.get("loss_percent"), "%")
        number(base + 3, scope + " TCP", data.get(scope + " TCP"))

    dns_failed = 0
    dns_slow = False
    for i, scope in enumerate(SCOPES[1:]):
        elapsed = data[scope + " DNS"]
        dns_failed += elapsed is None
        dns_slow |= slow(scope, "DNS", elapsed)
        number(23 + i, scope + " DNS", elapsed)
        web = data[scope + " HTTPS"]
        state = WARN if not web else OK
        if web:
            expected = cfg[scope.upper() + "_STATUS"]
            if web["status"] != expected:
                notes.append(
                    f"{scope} {web_protocol(cfg, scope)}: "
                    f"HTTP {web['status']}, expected {expected}"
                )
                state = WARN
            if slow(scope, "HTTPS", web["ms"]):
                state = WARN
        status(25 + i * 2, scope + " HTTPS", state)
        number(26 + i * 2, scope + " HTTPS TTFB", web["ms"] if web else None)
    status(
        22, "DNS", DOWN if dns_failed == 2 else WARN if dns_failed or dns_slow else OK
    )
    pi = data["Pi"] or {}
    # Latched firmware flags describe past events, not the current sample.
    trouble = bool(pi.get("flags", 0) & 15) or not pi or (pi.get("temp") or 0) >= 80
    if trouble:
        notes.append("Probe: check temperature, throttling and power")
    for scope in SCOPES[1:]:
        if skips_verification(cfg, scope):
            notes.append(scope + " HTTPS: certificate verification disabled")
    status(29, "Probe", WARN if trouble else OK)
    number(30, "Temperature", pi.get("temp"), "C")
    number(31, "Load (1 minute)", pi.get("load"), "load")
    number(32, "Available RAM", pi.get("ram"), "MiB")
    return sorted(channels, key=lambda item: item["id"]), notes


def work(args):
    if args.self_check:
        for tool in ("getent", "curl"):
            if not shutil.which(tool):
                raise ValueError("Missing " + tool)
        helper({"action": "ping"}, 10)
        return {
            "version": 2,
            "status": "ok",
            "message": "Local checks passed.",
            "channels": [
                {
                    "id": 29,
                    "name": "Probe Status",
                    "type": "lookup",
                    "lookup_name": "prtg.sitecheck.status",
                    "value": OK,
                }
            ],
        }
    cfg = configuration(args)
    started = time.monotonic()
    data = measure(cfg)
    channels, notes = present(cfg, data)
    summary = "; ".join(notes)[:1800] or "All site checks passed."
    if "LAN TCP skipped" in data and cfg["LAN_TCP_MISSING"] == "skip":
        notes.append("LAN TCP skipped. " + data["LAN TCP skipped"])
    if "LAN TCP note" in data:
        notes.append("LAN TCP: " + data["LAN TCP note"])
    failed = any(c["type"] == "lookup" and c["value"] == DOWN for c in channels)
    try:
        runpy.run_path(LOG_CLIENT)["report"](
            {
                "sensor": "site-check",
                "started": started,
                "config": cfg,
                "target": args.profile,
                "result": "error" if failed else "ok",
                "code": "unavailable" if failed else "ok",
                "stage": "measure",
                "summary": summary,
                "diagnostics": notes,
                "details": {"checks": data},
                "channels": [
                    (c["name"], c["value"], c.get("display_unit", ""), "")
                    for c in channels
                ],
            }
        )
    except Exception:
        # A missing log receiver must not discard the measurement.
        pass
    return {"version": 2, "status": "ok", "message": summary, "channels": channels}


if __name__ == "__main__":
    try:
        result = work(setup())
    except (ValueError, KeyError) as error:
        result = {
            "version": 2,
            "status": "error",
            "message": "Check site-check configuration: " + str(error)[:200],
        }
    except OSError:
        result = {
            "version": 2,
            "status": "error",
            "message": "Check profile and ICMP helper installation.",
        }
    print(json.dumps(result))
    sys.exit(0)
