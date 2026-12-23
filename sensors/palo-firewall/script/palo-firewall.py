#!/usr/bin/env python3

"""Script v2 sensor: three readings from a Palo Alto firewall.

    --check dhcp      free addresses in the DHCP pool of one interface
    --check routes    size of the routing table, summed over all routers
    --check user-ids  number of IP addresses User-ID knows a user for

The API key stays out of reach of this script and of PRTG. It lives in a
profile only root can read, and the query itself runs in a service of its own
behind /run/prtg-sensor-palo-firewall.sock. This script names the check, the
firewall and the profile, and gets numbers back.

A run without a reading ends as a sensor error. A zero in "Remaining IPs"
would claim an exhausted pool while the firewall merely did not answer.
"""

import argparse
import json
import random
import re
import runpy
import shlex
import socket
import sys
import time
from typing import Any, NoReturn

HELPER_SOCKET = "/run/prtg-sensor-palo-firewall.sock"
LOG_CLIENT = "/usr/local/lib/prtg-nats/sensor_log.py"
CHECKS = ("dhcp", "routes", "user-ids")
MIN_TIMEOUT_MS = 1000
MAX_TIMEOUT_MS = 25000

# systemd serves four connections at once and closes any further one without
# an answer. Sensors that PRTG starts together would run into that.
BUSY_ATTEMPTS = 6
BUSY_PAUSE_SECONDS = 1.0

ALARM_LOOKUP = "prtg.standardlookups.yesno.stateyesok"

# Channel number, name, key in the helper's answer. The first one listed is
# what PRTG shows as the primary value.
CHANNELS = {
    "dhcp": (
        (10, "Remaining IPs", "remaining"),
        (11, "Total IPs", "total"),
        (12, "Allocated IPs", "allocated"),
        (13, "Allocated Percent", "percent"),
    ),
    "routes": (
        (20, "Routes: All Active (sum)", "active"),
        (21, "Routes: All Total (sum)", "total"),
        (22, "Routes: IPv4 Total (sum)", "ipv4"),
        (23, "Routes: IPv6 Total (sum)", "ipv6"),
        (24, "Routes: Static Total (sum)", "static"),
        (25, "Routes: BGP Total (sum)", "bgp"),
        (26, "Routes: Connected Total (sum)", "connected"),
    ),
    "user-ids": (
        (30, "Current User-IDs", "count"),
    ),
}


class ConfigError(Exception):
    """The parameters do not add up to a runnable query."""


class Failed(Exception):
    def __init__(self, code: str, message: str, stage: str):
        super().__init__(message)
        self.code = code
        self.message = message
        self.stage = stage


class ReportingParser(argparse.ArgumentParser):
    """Carry argparse's message into the sensor result instead of stderr."""

    def error(self, message) -> NoReturn:
        raise ConfigError(message)


def setup():
    argparser = ReportingParser(
        description="The script reads a value from a Palo Alto firewall.")
    argparser.add_argument("--host", default="",
                           help="Address of the firewall, as listed in the profile.")
    argparser.add_argument("--check", choices=CHECKS, default="dhcp",
                           help="What to read: dhcp, routes or user-ids.")
    argparser.add_argument("--interface", default="",
                           help="Interface with the DHCP server, for example "
                                "ethernet1/2.10. Only for the dhcp check.")
    argparser.add_argument("--profile", default="default",
                           help="Name of the deployed profile with the API key.")
    argparser.add_argument("--timeout-ms", type=int, default=20000,
                           help="Milliseconds to wait for the firewall.")
    argparser.add_argument("--self-check", action="store_true",
                           help="Only verify that the sensor is able to run.")
    try:
        # Is a terminal?
        if sys.stdin.isatty():
            args = argparser.parse_args()
        else:
            args = argparser.parse_args(shlex.split(sys.stdin.read().rstrip()))
    except ConfigError as problem:
        fail(str(problem))
    except ValueError:
        # shlex.split fails on an unpaired quotation mark.
        fail("Could not read the parameters: an unmatched quote. Check the "
             "configured parameters.")
    return vars(args)


def validate(args: dict[str, Any]) -> None:
    if not args["host"]:
        raise ConfigError("Add the address of the firewall: --host %host")
    if args["check"] == "dhcp" and not args["interface"]:
        raise ConfigError("The dhcp check needs an interface, for example "
                          "--interface ethernet1/2.10")
    if args["check"] != "dhcp" and args["interface"]:
        raise ConfigError("--interface only applies to --check dhcp")
    if args["interface"] and not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9/._-]{0,62}", args["interface"]):
        raise ConfigError("--interface is not a valid interface name")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", args["profile"]):
        raise ConfigError("--profile is not a valid profile name")
    if not MIN_TIMEOUT_MS <= args["timeout_ms"] <= MAX_TIMEOUT_MS:
        raise ConfigError("--timeout-ms must be between %d and %d"
                          % (MIN_TIMEOUT_MS, MAX_TIMEOUT_MS))


def ask_helper(job: dict[str, Any], timeout: float) -> bytes:
    """One exchange with the service; empty if it had no slot free."""
    answer = bytearray()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout)
        connection.connect(HELPER_SOCKET)
        try:
            connection.sendall(json.dumps(job).encode("utf-8"))
            # Only end-of-file tells the service the task is complete.
            connection.shutdown(socket.SHUT_WR)
            while True:
                chunk = connection.recv(65536)
                if not chunk:
                    break
                answer.extend(chunk)
        except (BrokenPipeError, ConnectionResetError):
            return b""
        except OSError as error:
            # shutdown() on a socket the far end already closed.
            if isinstance(error, (TimeoutError, socket.timeout)):
                raise
            return b""
    return bytes(answer)


def call_helper(job: dict[str, Any], timeout: float) -> dict[str, Any]:
    try:
        for attempt in range(BUSY_ATTEMPTS):
            if attempt:
                time.sleep(BUSY_PAUSE_SECONDS * random.uniform(0.5, 1.5))
            answer = ask_helper(job, timeout)
            if answer.strip():
                break
        else:
            raise Failed("helper-busy", "The privileged helper returned no "
                         "answer. Too many sensors may run at once.", "helper")
    except (TimeoutError, socket.timeout):
        raise Failed("helper-timeout", "The privileged helper did not answer "
                     "in time.", "helper") from None
    except FileNotFoundError:
        raise Failed("helper-unavailable", "The privileged helper is not "
                     "installed on this probe (%s is missing)."
                     % HELPER_SOCKET, "helper") from None
    except PermissionError:
        raise Failed("helper-unavailable", "Not allowed to reach the "
                     "privileged helper.", "helper") from None
    except OSError:
        raise Failed("helper-unavailable", "The privileged helper is not "
                     "running. Check prtg-sensor-palo-firewall.socket on this "
                     "probe.", "helper") from None
    try:
        result = json.loads(answer.decode("utf-8"))
        if not isinstance(result, dict):
            raise ValueError
    except ValueError:
        raise Failed("helper-unavailable", "The privileged helper returned an "
                     "unreadable answer.", "helper") from None
    if result.get("result") != "ok":
        raise Failed(str(result.get("code") or "internal-error"),
                     str(result.get("message") or "The query failed"), "query")
    return result


def present(args: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    channels = []
    for identifier, name, key in CHANNELS[args["check"]]:
        if key == "percent":
            channels.append({"id": identifier, "name": name, "type": "float",
                             "kind": "percent", "value": round(values[key], 2)})
        else:
            channels.append({"id": identifier, "name": name, "type": "integer",
                             "value": values[key]})
    return {"version": 2, "status": "ok", "message": describe(args, values),
            "channels": channels}


def describe(args: dict[str, Any], values: dict[str, Any]) -> str:
    if args["check"] == "dhcp":
        return "Remaining IPs in scope %s: %d of %d" % (
            args["interface"], values["remaining"], values["total"])
    if args["check"] == "routes":
        return ("VRs=%(routers)d; All=%(total)d, v4=%(ipv4)d, v6=%(ipv6)d, "
                "BGP=%(bgp)d, Static=%(static)d, Conn=%(connected)d" % values)
    return "User-IDs: %d" % values["count"]


def self_check(args: dict[str, Any]) -> dict[str, Any]:
    try:
        call_helper({"action": "ping"}, 30)
        if args["host"]:
            validate(args)
    except Failed as failure:
        fail("Self-check failed: %s" % failure.message)
    except ConfigError as problem:
        fail(str(problem))
    return {"version": 2, "status": "ok",
            "message": "The privileged helper is reachable.",
            "channels": [{"id": 10, "name": "Test Result", "type": "lookup",
                          "lookup_name": ALARM_LOOKUP, "value": 1}]}


def work(args: dict[str, Any]):
    if args["self_check"]:
        return self_check(args)
    try:
        validate(args)
    except ConfigError as problem:
        fail(str(problem))

    job = {key: args[key] for key in
           ("check", "host", "interface", "profile", "timeout_ms")}
    label = " ".join(filter(None, (args["host"], args["check"],
                                   args["interface"])))
    run = {"sensor": "palo-firewall", "started": time.monotonic(),
           "config": job, "target": label, "channels": [], "diagnostics": [],
           "details": {"firewall": args["host"], "check": args["check"],
                       "interface": args["interface"] or None}}
    failure = None
    values: dict[str, Any] = {}
    try:
        # The helper spends the timeout once on connecting, once on reading.
        values = call_helper(job, args["timeout_ms"] / 500.0 + 5)["values"]
        result = present(args, values)
        run.update(result="ok", code="ok", summary=result["message"])
        run["channels"] = [(key, value, "%" if key == "percent" else "count",
                            None) for key, value in values.items()]
    except Failed as problem:
        failure = problem
    except (KeyError, TypeError, ValueError):
        failure = Failed("unexpected-answer", "The privileged helper returned "
                         "an incomplete answer.", "helper")
    if failure:
        run.update(code=failure.code, summary=failure.message,
                   stage=failure.stage)
    try:
        runpy.run_path(LOG_CLIENT)["report"](run)
    except Exception:
        # Logging must never replace a PRTG result.
        pass
    if failure:
        return {"version": 2, "status": "error",
                "message": "%s (%s)" % (failure.message, failure.code)}
    return result


def fail(message: str) -> NoReturn:
    print(json.dumps({"version": 2, "status": "error",
                      "message": message[:2000]}))
    sys.exit(0)


if __name__ == "__main__":
    # Scripts always need to exit with EXITCODE=0.
    print(json.dumps(work(setup())))
    sys.exit(0)
