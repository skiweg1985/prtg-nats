---
title: Roles and permissions
role: operator
updated: 2026-12-23
---

# Roles and permissions

Permissions are fine-grained; roles are only bundles of them. That keeps the
door open for a custom role later without touching a single endpoint.

## The three roles

| Role | May |
| --- | --- |
| **Viewer** | read everything: status, probes, sensors, jobs, logs, audit records |
| **Operator** | also deploy sensors, apply configuration, run checks, retry and cancel jobs, manage measurement endpoints |
| **Administrator** | also manage accounts, rotate credentials, renew certificates, choose which outside CAs may be trusted, add and remove probes, change system settings, restart services, restore runtime exports and update the stack |

The line between operator and administrator is deliberate: an operator keeps
the fleet running, an administrator changes what the fleet is.

## The permissions behind them

```text
probe.read        probe.create     probe.update     probe.delete
probe.reconcile
sensor.read       sensor.deploy    sensor.remove    sensor.configure
deployment.read   deployment.create
job.read          job.retry        job.cancel
credential.read   credential.rotate
certificate.read  certificate.renew  certificate.trust
iperf.read        iperf.manage
system.read       system.restart   system.settings  system.update
system.restore
audit.read        user.manage      role.manage
```

`system.restore` covers both preview and confirmation. Before the first
account exists, [restore during setup](../guides/operations.md#on-a-rebuilt-server)
requires the host's setup code for both steps instead.

`iperf.manage` covers the endpoint itself - setting one up, rotating its
password, taking it away. Handing its credentials to a probe or taking them
back needs `sensor.deploy` instead: that writes to a probe, and who may change
what a probe holds is a different question from who may run a measurement
endpoint.

`certificate.trust` decides which outside CAs this installation offers to its
probes at all. It is separate from `certificate.renew`, which only replaces
the platform's own server certificate: whoever adds a CA here can make every
program on a probe's host accept certificates of that CA. It also covers which
CAs new probes get automatically. Assigning a CA that
is already on record to a probe, or taking it off, needs `probe.update`.

## How it is enforced

Every endpoint carries a permission dependency on the server. The interface
uses the same list only to hide controls the caller cannot use; hiding a button
is a courtesy, and the server refuses the request either way.

Two tests keep that true:

- one walks the router and fails if any endpoint has no permission dependency,
  with a short list of documented exceptions such as signing in;
- one signs in as each role in turn and checks that the boundaries hold end to
  end.

Retrying a job is not a way around this: it needs `job.retry` and the
permission of the job it repeats.

A refusal names the permission that was missing, so an operator can ask for the
right thing rather than reporting "access denied".

## The last administrator

An account cannot be stripped of the administrator role, deactivated or deleted
when it is the last one holding it.

## Sessions

Sign-in creates a session on the server and hands the browser an opaque
identifier in an HttpOnly, Secure, SameSite=Lax cookie. Nothing sensitive is
kept in JavaScript, and an administrator can end a session immediately.

- A session expires after twelve hours, or after sixty minutes of inactivity.
- Changing a password ends every session of that account; the browser that
  changed it gets a fresh one.
- An account created with "must change password" can sign in with its initial
  password, but the server refuses every request except changing that password
  and signing out until it is changed. The interface shows only that form.
- Five failed attempts start an exponential back-off, capped at fifteen
  minutes. It is a delay, never a permanent lock-out that would need a second
  administrator to undo. A wrong current password when changing it counts the
  same way, so a session alone does not allow guessing the password.

## What is recorded

Every action that changes something writes an audit record: who, what, which
object, the state before and after, the result, the job it started, and the
source address. Failed sign-ins are recorded too - they are the only trace an
attempted intrusion leaves.

Audit records cannot be changed or deleted. A database trigger refuses `UPDATE`
and `DELETE` on the table, so a maintenance script reaching past the
application fails as well.

Secrets never reach an audit record. Values are redacted by field name and by
shape - passwords, tokens, private keys, bcrypt hashes and generated hex
secrets - and a test throws a structure full of secrets at the writer and fails
if any of it survives.

## OIDC

Not in this version. Local accounts are the built-in way in because this
platform is also the recovery path for the NATS backbone: it has to work when
the identity provider is exactly what is broken. OIDC is planned beside local
accounts, never instead of them - see
[ADR 0003](../architecture/decisions/0003-local-accounts-first.md).
