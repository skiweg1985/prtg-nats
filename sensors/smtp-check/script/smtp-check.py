#!/usr/bin/env python3

"""Script v2 sensor: does an SMTP server answer, and how fast.

Connects, greets with EHLO, switches to TLS where configured and greets again
- the part every mail client goes through before it signs in. It neither
signs in nor sends a message, so it needs no account and leaves nothing in a
mailbox.

The certificate is verified by default. A submission server with an expired
certificate is down for its clients, even though the port still answers.
"""

import argparse
import json
import re
import runpy
import shlex
import smtplib
import socket
import ssl
import sys
import time
from typing import Any, NoReturn

LOG_CLIENT = "/usr/local/lib/prtg-nats/sensor_log.py"
SECURITY = ("starttls", "tls", "none")
MIN_TIMEOUT_MS = 100
MAX_TIMEOUT_MS = 50000
ALARM_LOOKUP = "prtg.standardlookups.yesno.stateyesok"


class ConfigError(Exception):
    """The parameters do not add up to a runnable test."""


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
        description="The script tests an SMTP server without sending mail.")
    argparser.add_argument("--host", default="",
                           help="Name of the SMTP server, as in its certificate.")
    argparser.add_argument("--port", type=int, default=587,
                           help="TCP port of the SMTP server.")
    argparser.add_argument("--security", choices=SECURITY, default="starttls",
                           help="starttls to switch to TLS after connecting, tls "
                                "for TLS from the start, none for plain SMTP.")
    argparser.add_argument("--skip-verify", action="store_true",
                           help="Accept any certificate.")
    argparser.add_argument("--timeout-ms", type=int, default=30000,
                           help="Milliseconds the whole test may take.")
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
        raise ConfigError("Add the name of the server: --host %host")
    if not re.fullmatch(r"[A-Za-z0-9.:_-]{1,253}", args["host"]):
        raise ConfigError("--host is not a valid name or address")
    if not 1 <= args["port"] <= 65535:
        raise ConfigError("--port must be between 1 and 65535")
    if not MIN_TIMEOUT_MS <= args["timeout_ms"] <= MAX_TIMEOUT_MS:
        raise ConfigError("--timeout-ms must be between %d and %d"
                          % (MIN_TIMEOUT_MS, MAX_TIMEOUT_MS))


def test(args: dict[str, Any]) -> float:
    """Go through the greeting once and return the time it took in ms."""
    context = ssl.create_default_context()
    if args["skip_verify"]:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    started = time.monotonic()
    deadline = started + args["timeout_ms"] / 1000.0
    # The name for EHLO is given, smtplib would look it up in DNS and that
    # time would count as the server's.
    options = {"local_hostname": socket.gethostname(),
               "timeout": args["timeout_ms"] / 1000.0}
    server = None
    stage = "connect"

    def next_step(name):
        nonlocal stage
        stage = name
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        server.sock.settimeout(remaining)

    try:
        if args["security"] == "tls":
            server = smtplib.SMTP_SSL(args["host"], args["port"],
                                      context=context, **options)
        else:
            server = smtplib.SMTP(args["host"], args["port"], **options)
        next_step("ehlo")
        server.ehlo_or_helo_if_needed()
        if args["security"] == "starttls":
            if not server.has_extn("starttls"):
                raise Failed("no-starttls", "The server does not offer "
                             "STARTTLS.", stage)
            next_step("starttls")
            server.starttls(context=context)
            next_step("ehlo-tls")
            server.ehlo_or_helo_if_needed()
        elapsed = (time.monotonic() - started) * 1000.0
        try:
            next_step("quit")
            server.quit()
        except (OSError, smtplib.SMTPException):
            # The server answered everything asked of it. How it hangs up
            # says nothing about whether clients can use it.
            pass
        return elapsed
    except ssl.SSLCertVerificationError as error:
        raise Failed("certificate-invalid", certificate_problem(error),
                     stage) from None
    except ssl.SSLError:
        raise Failed("tls-failed", "The TLS handshake failed.", stage) from None
    except (TimeoutError, socket.timeout):
        raise Failed("timeout", "The server did not answer in time.",
                     stage) from None
    except ConnectionRefusedError:
        raise Failed("refused", "The server refused the connection.",
                     stage) from None
    except socket.gaierror:
        raise Failed("resolve-failed", "The name of the server does not "
                     "resolve.", stage) from None
    except smtplib.SMTPResponseException as error:
        raise Failed("rejected", "The server answered with code %d."
                     % error.smtp_code, stage) from None
    except (OSError, smtplib.SMTPException):
        raise Failed("connection-lost", "The connection to the server failed.",
                     stage) from None
    finally:
        if server is not None:
            server.close()


def certificate_problem(error: ssl.SSLCertVerificationError) -> str:
    # OpenSSL's codes; its text could repeat data the server chose.
    return {
        10: "The certificate has expired.",
        9: "The certificate is not valid yet. Check the clock of the probe.",
        18: "The certificate is self-signed.",
        62: "The certificate does not match the name of the server.",
        64: "The certificate does not match the address of the server.",
    }.get(error.verify_code, "The probe does not trust the certificate.")


def self_check(args: dict[str, Any]) -> dict[str, Any]:
    if args["host"]:
        try:
            validate(args)
        except ConfigError as problem:
            fail(str(problem))
    return {"version": 2, "status": "ok", "message": "The sensor can run.",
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
           ("host", "port", "security", "skip_verify", "timeout_ms")}
    endpoint = "%s:%d" % (args["host"], args["port"])
    run = {"sensor": "smtp-check", "started": time.monotonic(), "config": job,
           "target": "%s %s" % (endpoint, args["security"]), "channels": [],
           "diagnostics": [], "details": {"endpoint": endpoint,
                                          "security": args["security"]}}
    failure = None
    elapsed = 0.0
    try:
        elapsed = test(args)
        run.update(result="ok", code="ok",
                   summary="Answered in %d ms" % round(elapsed))
        run["channels"].append(("response_time", elapsed, "ms", None))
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
    return {"version": 2, "status": "ok", "message": run["summary"],
            "channels": [{"id": 10, "name": "Response Time", "type": "float",
                          "kind": "time_milliseconds",
                          "value": round(elapsed, 2)}]}


def fail(message: str) -> NoReturn:
    print(json.dumps({"version": 2, "status": "error",
                      "message": message[:2000]}))
    sys.exit(0)


if __name__ == "__main__":
    # Scripts always need to exit with EXITCODE=0.
    print(json.dumps(work(setup())))
    sys.exit(0)
