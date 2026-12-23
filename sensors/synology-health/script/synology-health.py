#!/usr/bin/env python3

"""Script v2 sensor: state of a Synology NAS over SNMP v2c.

    --check system                     system state, temperature, memory, load
    --check disk --name "Disk 1"       state and temperature of one disk
    --check volume --name "Volume 1"   state of one volume or storage pool

Disks and volumes are addressed by the name DSM shows, not by their index: the
index moves when a disk is added, and the sensor would silently watch another
one.

Python ships no SNMP client, and a package would mean a virtual environment
on every probe for a handful of numbers. The few message types needed are
encoded here.

The community lives in a profile on the probe. A run without a reading ends
as a sensor error, never as a zero.
"""

import argparse
import json
import os
import random
import re
import runpy
import shlex
import socket
import sys
import time
from typing import Any, NoReturn, Optional

PROFILE_DIR = "/etc/prtg-nats/sensors/synology-health/profiles"
LOG_CLIENT = "/usr/local/lib/prtg-nats/sensor_log.py"
CHECKS = ("system", "disk", "volume")
SNMP_PORT = 161
ATTEMPTS = 3
MIN_TIMEOUT_MS = 100
MAX_TIMEOUT_MS = 10000
# A NAS with expansion units stays well below this. It ends a walk through a
# table that never does.
MAX_ROWS = 512

ALARM_LOOKUP = "prtg.standardlookups.yesno.stateyesok"
STATUS_LOOKUP = "prtg.standardlookups.Synology.Status"
DISK_LOOKUP = "prtg.standardlookups.Synology.DiskStatus"
RAID_LOOKUP = "prtg.standardlookups.Synology.RaidStatus"

# SYNOLOGY-SYSTEM-MIB, SYNOLOGY-DISK-MIB, SYNOLOGY-RAID-MIB and UCD-SNMP-MIB.
SYSTEM = {
    "status": "1.3.6.1.4.1.6574.1.1.0",
    "temperature": "1.3.6.1.4.1.6574.1.2.0",
    "cpu_fan": "1.3.6.1.4.1.6574.1.4.2.0",
    "swap_total": "1.3.6.1.4.1.2021.4.3.0",
    "memory_total": "1.3.6.1.4.1.2021.4.5.0",
    "memory_unused": "1.3.6.1.4.1.2021.4.6.0",
    "total_free": "1.3.6.1.4.1.2021.4.11.0",
    "memory_buffers": "1.3.6.1.4.1.2021.4.14.0",
    "memory_cached": "1.3.6.1.4.1.2021.4.15.0",
    "load": "1.3.6.1.4.1.2021.10.1.5.1",
}
DISK_NAME = "1.3.6.1.4.1.6574.2.1.1.2"
DISK_STATUS = "1.3.6.1.4.1.6574.2.1.1.5"
DISK_TEMPERATURE = "1.3.6.1.4.1.6574.2.1.1.6"
RAID_NAME = "1.3.6.1.4.1.6574.3.1.1.2"
RAID_STATUS = "1.3.6.1.4.1.6574.3.1.1.3"

DISK_STATES = {1: "normal", 2: "initialized", 3: "not initialized",
               4: "system partition failed", 5: "crashed"}
RAID_STATES = {1: "normal", 2: "repairing", 3: "migrating", 4: "expanding",
               5: "deleting", 6: "creating", 7: "syncing",
               8: "parity checking", 9: "assembling", 10: "canceling",
               11: "degraded", 12: "crashed", 13: "scrubbing",
               14: "deploying", 15: "undeploying", 16: "mounting cache",
               17: "unmounting cache", 18: "expanding", 19: "converting",
               20: "migrating", 21: "unknown"}

GET = 0xA0
RESPONSE = 0xA2
GET_BULK = 0xA5
INTEGERS = (0x02, 0x41, 0x42, 0x43, 0x46)
MISSING = (0x80, 0x81, 0x82)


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
        description="The script reads the state of a Synology NAS.")
    argparser.add_argument("--host", default="", help="Address of the NAS.")
    argparser.add_argument("--check", choices=CHECKS, default="system",
                           help="What to read: system, disk or volume.")
    argparser.add_argument("--name", default="",
                           help="Name of the disk, volume or storage pool as "
                                "shown in DSM, for example \"Disk 1\".")
    argparser.add_argument("--profile", default="default",
                           help="Name of the deployed profile with the SNMP "
                                "community.")
    argparser.add_argument("--timeout-ms", type=int, default=3000,
                           help="Milliseconds to wait for a single answer.")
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
        raise ConfigError("Add the address of the NAS: --host %host")
    if args["check"] != "system" and not args["name"]:
        raise ConfigError('The %s check needs a name, for example --name "%s"'
                          % (args["check"], "Disk 1" if args["check"] == "disk"
                             else "Volume 1"))
    if args["check"] == "system" and args["name"]:
        raise ConfigError("--name only applies to the disk and volume checks")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", args["profile"]):
        raise ConfigError("--profile is not a valid profile name")
    if not MIN_TIMEOUT_MS <= args["timeout_ms"] <= MAX_TIMEOUT_MS:
        raise ConfigError("--timeout-ms must be between %d and %d"
                          % (MIN_TIMEOUT_MS, MAX_TIMEOUT_MS))


def read_community(profile: str) -> str:
    missing = Failed("profile-missing", "The profile is not deployed to this "
                     "probe or has no COMMUNITY.", "profile")
    try:
        descriptor = os.open(os.path.join(PROFILE_DIR, profile + ".env"),
                             os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, encoding="utf-8") as handle:
            if os.fstat(descriptor).st_mode & 0o007:
                raise Failed("profile-missing", "The profile is readable for "
                             "every user of the probe.", "profile")
            lines = handle.read(65536).splitlines()
    except (OSError, UnicodeDecodeError):
        raise missing from None
    for line in lines:
        key, _, value = line.strip().partition("=")
        if key.strip() == "COMMUNITY" and value.strip():
            return value.strip()
    raise missing


# --- SNMP v2c ----------------------------------------------------------------

def encode(tag: int, payload: bytes) -> bytes:
    size = len(payload)
    if size < 0x80:
        return bytes((tag, size)) + payload
    length = size.to_bytes((size.bit_length() + 7) // 8, "big")
    return bytes((tag, 0x80 | len(length))) + length + payload


def encode_integer(value: int) -> bytes:
    return encode(0x02, value.to_bytes(value.bit_length() // 8 + 1, "big",
                                       signed=True))


def encode_oid(oid: str) -> bytes:
    numbers = [int(part) for part in oid.split(".")]
    payload = bytearray()
    for number in [numbers[0] * 40 + numbers[1]] + numbers[2:]:
        groups = [number & 0x7F]
        while number > 0x7F:
            number >>= 7
            groups.append(number & 0x7F | 0x80)
        payload.extend(reversed(groups))
    return encode(0x06, bytes(payload))


def decode(data: bytes, offset: int) -> tuple[int, bytes, int]:
    """Tag, content and end of the element at an offset."""
    tag, size = data[offset], data[offset + 1]
    offset += 2
    if size & 0x80:
        count = size & 0x7F
        size = int.from_bytes(data[offset:offset + count], "big")
        offset += count
    if offset + size > len(data):
        raise ValueError
    return tag, data[offset:offset + size], offset + size


def children(data: bytes) -> list[tuple[int, bytes]]:
    items, offset = [], 0
    while offset < len(data):
        tag, content, offset = decode(data, offset)
        items.append((tag, content))
    return items


def decode_oid(data: bytes) -> str:
    numbers, value = [], 0
    for byte in data:
        value = value << 7 | byte & 0x7F
        if not byte & 0x80:
            numbers.append(value)
            value = 0
    first = min(numbers[0] // 40, 2)
    return ".".join(map(str, [first, numbers[0] - 40 * first] + numbers[1:]))


def decode_value(tag: int, content: bytes):
    if tag in INTEGERS:
        return int.from_bytes(content, "big", signed=tag == 0x02)
    if tag == 0x04:
        return content.decode("utf-8", "replace").strip("\x00 ")
    return None


class Client:
    def __init__(self, host: str, community: str, timeout: float):
        try:
            family, kind, protocol, _, address = socket.getaddrinfo(
                host, SNMP_PORT, type=socket.SOCK_DGRAM)[0]
        except (OSError, UnicodeError):
            raise Failed("resolve-failed", "The name of the NAS does not "
                         "resolve.", "connect") from None
        self.community = community.encode("utf-8")
        self.timeout = timeout
        self.socket = socket.socket(family, kind, protocol)
        try:
            # Connected, so the kernel drops answers from anyone else.
            self.socket.connect(address)
        except OSError:
            self.socket.close()
            raise Failed("unreachable", "The NAS is not reachable.",
                         "connect") from None

    def close(self):
        self.socket.close()

    def request(self, kind: int, oids: list[str], repetitions: int = 0):
        identifier = random.randrange(1, 2 ** 31)
        bindings = b"".join(encode(0x30, encode_oid(oid) + b"\x05\x00")
                            for oid in oids)
        # The two numbers after the ID are error status and index in a GET,
        # non-repeaters and repetitions in a GETBULK.
        message = encode(0x30, encode_integer(1)
                         + encode(0x04, self.community)
                         + encode(kind, encode_integer(identifier)
                                  + encode_integer(0)
                                  + encode_integer(repetitions)
                                  + encode(0x30, bindings)))
        for _ in range(ATTEMPTS):
            deadline = time.monotonic() + self.timeout
            try:
                self.socket.send(message)
                while (remaining := deadline - time.monotonic()) > 0:
                    self.socket.settimeout(remaining)
                    answer = self.read(self.socket.recv(65535), identifier)
                    if answer is not None:
                        return answer
            except (TimeoutError, socket.timeout):
                continue
            except OSError:
                raise Failed("unreachable", "The NAS rejects SNMP or is not "
                             "reachable.", "query") from None
        # A wrong community looks exactly like this: the agent stays silent.
        raise Failed("no-answer", "The NAS does not answer SNMP. Check the "
                     "community and whether SNMP v2c is enabled.", "query")

    @staticmethod
    def read(data: bytes, identifier: int):
        """The values of an answer, None for a packet that is not ours."""
        try:
            _, message, _ = decode(data, 0)
            _, _, (kind, body) = children(message)
            received, status, _, (_, bindings) = children(body)
            if (kind != RESPONSE or
                    decode_value(*received) != identifier):
                return None
            code = decode_value(*status)
            values = []
            for _, binding in children(bindings):
                (_, oid), (tag, content) = children(binding)
                values.append((decode_oid(oid),
                               None if tag in MISSING
                               else decode_value(tag, content)))
        except (ValueError, IndexError):
            return None
        if code:
            raise Failed("snmp-error", "The NAS answered with SNMP error %d."
                         % code, "query")
        return values

    def get(self, oids: list[str]) -> list[Any]:
        found = dict(self.request(GET, oids))
        return [found.get(oid) for oid in oids]

    def column(self, column: str) -> dict[str, Any]:
        """One table column by row index."""
        rows: dict[str, Any] = {}
        prefix, last = column + ".", column
        while len(rows) < MAX_ROWS:
            before = len(rows)
            for oid, value in self.request(GET_BULK, [last], 20):
                if not oid.startswith(prefix) or value is None:
                    return rows
                rows[oid[len(prefix):]] = value
                last = oid
            if len(rows) == before:
                break
        return rows


# --- Readings ----------------------------------------------------------------

def number(value) -> Optional[int]:
    return value if isinstance(value, int) else None


def read_system(client: Client) -> dict[str, Any]:
    values = dict(zip(SYSTEM, map(number, client.get(list(SYSTEM.values())))))
    if values["status"] is None:
        raise Failed("unexpected-answer", "The device answers SNMP but has no "
                     "Synology system state.", "query")
    total, unused = values.pop("memory_total"), values.pop("memory_unused")
    buffers = values.pop("memory_buffers") or 0
    cached = values.pop("memory_cached") or 0
    swap, free = values.pop("swap_total"), values.pop("total_free")
    if total and free is not None:
        # The same figure as PRTG's own Synology system sensor: memory and
        # swap together, without cache.
        values["memory_free"] = min(100.0, 100.0 * free / (total + (swap or 0)))
    if total and unused is not None:
        # Linux fills free memory with cache and gives it back on demand.
        # This is what applications can still get.
        values["memory_available"] = min(
            100.0, 100.0 * (unused + buffers + cached) / total)
        values["memory_unused"] = 100.0 * unused / total
    if values["load"] is not None:
        values["load"] /= 100.0
    return values


def find_row(client: Client, column: str, name: str, what: str) -> str:
    names = client.column(column)
    for index, value in names.items():
        if str(value).strip().lower() == name.strip().lower():
            return index
    known = ", ".join(str(value) for value in list(names.values())[:20])
    raise Failed("not-found", "No %s has this name. The NAS reports: %s."
                 % (what, known or "none"), "query")


def read_disk(client: Client, name: str) -> dict[str, Any]:
    row = find_row(client, DISK_NAME, name, "disk")
    status, temperature = map(number, client.get(
        ["%s.%s" % (DISK_STATUS, row), "%s.%s" % (DISK_TEMPERATURE, row)]))
    if status is None:
        raise Failed("unexpected-answer", "The NAS reports no state for this "
                     "disk.", "query")
    return {"status": status, "temperature": temperature}


def read_volume(client: Client, name: str) -> dict[str, Any]:
    row = find_row(client, RAID_NAME, name, "volume or storage pool")
    status = number(client.get(["%s.%s" % (RAID_STATUS, row)])[0])
    if status is None:
        raise Failed("unexpected-answer", "The NAS reports no state for this "
                     "volume.", "query")
    return {"status": status}


# --- Result ------------------------------------------------------------------

def lookup(identifier: int, name: str, value, lookup_name: str):
    return {"id": identifier, "name": name, "type": "lookup",
            "lookup_name": lookup_name, "value": value}


def reading(identifier: int, name: str, value, **extra):
    return {"id": identifier, "name": name, "type": "float",
            "value": round(float(value), 2), **extra}


def present(args: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    status, temperature = values["status"], values.get("temperature")
    celsius = {"kind": "custom", "display_unit": "°C"}
    if args["check"] == "system":
        channels = [lookup(10, "System Status", status, STATUS_LOOKUP)]
        if temperature is not None:
            channels.append(reading(11, "Temperature", temperature, **celsius))
        if values.get("memory_free") is not None:
            channels.append(reading(12, "Memory Free", values["memory_free"],
                                    kind="percent"))
        if values.get("memory_available") is not None:
            channels.append(reading(15, "Memory Available",
                                    values["memory_available"], kind="percent"))
        if values["load"] is not None:
            channels.append(reading(13, "Load Average", values["load"]))
        if values["cpu_fan"] is not None:
            channels.append(lookup(14, "CPU Fan Status", values["cpu_fan"],
                                   STATUS_LOOKUP))
        message = "System %s" % ("normal" if status == 1 else "failed")
    elif args["check"] == "disk":
        channels = [lookup(20, "Disk Status", status, DISK_LOOKUP)]
        if temperature is not None:
            channels.append(reading(21, "Temperature", temperature, **celsius))
        message = "%s: %s" % (args["name"],
                              DISK_STATES.get(status, "state %d" % status))
    else:
        channels = [lookup(30, "Volume Status", status, RAID_LOOKUP)]
        message = "%s: %s" % (args["name"],
                              RAID_STATES.get(status, "state %d" % status))
    if temperature is not None:
        message += ", %d °C" % temperature
    return {"version": 2, "status": "ok", "message": message,
            "channels": channels}


def self_check(args: dict[str, Any]) -> dict[str, Any]:
    if args["host"]:
        try:
            validate(args)
        except ConfigError as problem:
            fail(str(problem))
    return {"version": 2, "status": "ok", "message": "The sensor can run.",
            "channels": [lookup(10, "Test Result", 1, ALARM_LOOKUP)]}


def measure(args: dict[str, Any], community: str) -> dict[str, Any]:
    client = Client(args["host"], community, args["timeout_ms"] / 1000.0)
    try:
        if args["check"] == "system":
            return read_system(client)
        read = read_disk if args["check"] == "disk" else read_volume
        return read(client, args["name"])
    finally:
        client.close()


UNITS = {"temperature": "°C", "memory_free": "%", "memory_available": "%",
         "memory_unused": "%", "load": "load"}


def work(args: dict[str, Any]):
    if args["self_check"]:
        return self_check(args)
    try:
        validate(args)
    except ConfigError as problem:
        fail(str(problem))

    job = {key: args[key] for key in
           ("host", "check", "name", "profile", "timeout_ms")}
    run = {"sensor": "synology-health", "started": time.monotonic(),
           "config": job, "channels": [], "diagnostics": [], "secrets": [],
           "target": " ".join(filter(None, (args["host"], args["check"],
                                            args["name"]))),
           "details": {"nas": args["host"], "check": args["check"],
                       "name": args["name"] or None}}
    failure = None
    try:
        community = read_community(args["profile"])
        run["secrets"].append(community)
        values = measure(args, community)
        result = present(args, values)
        run.update(result="ok", code="ok", summary=result["message"])
        run["channels"] = [(key, value, UNITS.get(key, "state"), None)
                           for key, value in values.items()]
    except Failed as problem:
        failure = problem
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
