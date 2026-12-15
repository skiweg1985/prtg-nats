---
title: Jobs and deployments
role: operator
updated: 2026-12-15
---

# Jobs and deployments

Anything that takes time or can fail becomes a job. That is what lets the
interface show progress instead of a spinner, and what lets an operator answer
"who deployed that, when, and what did the probe say" a week later.

## What a job carries

| | |
| --- | --- |
| Type and target | `sensor.deploy`, `internet-speed → 3 probes` |
| Status | queued, running, successful, failed, cancelled, partly successful |
| Steps | a named list; the interface shows "step 4 of 7" |
| Log | one line per event, with time, level, step, target |
| Result | what the job produced, per target |
| Error | a code, parameters, and the untranslated technical output |

## Steps

A job declares its steps before it starts. A sensor rollout, for example:

```text
resolve_targets → check_reachable → prepare → stage_files
                → activate → commit → verify
```

Starting a step finishes the previous one, and a failure marks the running step
failed and the remaining ones skipped. The step list is therefore a truthful
picture of where a rollout stopped, not a decoration.

## Why a rollout cannot go half-wrong quietly

The probe side implements the hard part, and the platform drives it:

1. every file is staged into a transaction;
2. activation installs the sensor and runs it once under the MPP service's own
   hardening, checking that it produces valid Script v2 JSON;
3. only then is the transaction committed.

If activation fails, the probe restores the previous state itself. The platform
reports what the probe said, verbatim, in the technical details.

Probes are handled one after another on purpose. A parallel rollout that half
succeeds is harder to reason about than a sequential one, and the slow part is
the self-test on the probe rather than anything on the server.

## Locks

A job declares what it needs exclusive use of - a probe, the NATS server, a
certificate - and takes all of them or none. A job that cannot get its
resources stays queued and says which job it is waiting for, rather than
racing it or failing.

That prevents the situations that used to need a written rule:

- two deployments writing the same sensor directory on one probe;
- a credential rotation during a probe onboarding;
- a probe being removed while a job is working on it.

A job lock has a lease. If a worker dies, the lease expires and a reaper frees
the resource for the next job.

The probe helper also protects the MPP configuration when a request comes
from outside the job queue. Staging credentials or a complete configuration
reserves it until commit or rollback. The helper rejects a competing change
and names the active transaction. A rollback for a different transaction
cannot overwrite the running configuration.

This reservation survives a lost SSH connection. With helper 26 or newer,
retry **Apply configuration** to resolve a pending platform transaction. The
platform checks the original id before it stages anything else. The helper
rolls back an unfinished change or reports that it already committed it. If
the outcome is still unknown, the platform keeps the id and stops.

An older helper can only roll back the exact id. If it answers anything else,
for example that no transaction is active, the change may already be
committed. The platform keeps the id and stops.

Only one answer about a missing transaction is accepted: helper 26 reports no
active transaction within the same attempt, before it confirmed staging the
id. Nothing can have been activated then. For an id kept from an earlier
attempt or from a restarted worker, the platform treats that answer as
unknown. The helper may never have recorded the id, for example because an
older helper staged it, so a retry that gets the same answer keeps the id
and stops again. Updating the helper to 26 does not supply the outcome of a
transaction an older helper started; it only reports outcomes for
transactions it stages itself.

While the outcome is unknown, check the probe and its inventory: whether the
MPP service runs with the configuration from this transaction, and whether
the probe id and access key match the platform. Until that is settled the
platform stages no other configuration and generates no new probe id or
access key. Clear the matching `PENDING_TRANSACTION` as described below only
once the outcome is confirmed, and never for a pending rotation.

After a committed change the platform checks the probe's identity before it
stages another configuration. If the id or access key is missing on the
platform, it recovers that value from the probe. If the probe cannot confirm
the identity, check the job log and the probe's configuration before retrying.
During a password change, only a confirmed rollback of the same transaction
allows the platform to restore the previous NATS password.

For a transaction started outside the platform, first check that the original
operation has stopped. Use the exact id from `Configuration transaction ID
is active` to roll it back on the probe, then retry the job:

```bash
printf 'rollback\t%s\n' ID | sudo /usr/local/sbin/prtg-nats-probe-helper
```

If the service fails to restart during rollback, the helper keeps the snapshot.
Correct the service failure and repeat the rollback with the same id. Until it
succeeds the helper also blocks package changes and retirement. If a shell
commit lost its reply, repeating `commit` with that exact id returns the last
commit receipt. After confirming the outcome, clear only the matching
`PENDING_TRANSACTION` in `runtime/probes/USER.env` if the shell did not clear
it. Never clear a pending platform rotation this way.

## Live output

The job detail page fetches the stored log, then subscribes to a server-sent
event stream from the last line it has. A page opened after a job finished
shows exactly what a page that watched it happen shows.

A stream that drops is picked up again from the last line the page holds, so a
proxy timeout, a laptop waking up or a short network outage costs a moment of
"reconnecting" rather than the rest of the job. The retries wait a little
longer each time - one second, then two, five, ten, thirty - and a network
coming back or the tab coming forward tries again straight away instead of
sitting out the wait. Once those attempts are used up the page says the
connection is gone and offers a button, which is the honest version of a log
that has stopped moving. Nothing is lost in the gap: the stream replays
everything after the line the page resumed from.

Each line carries a code and parameters, which the browser turns into a
sentence in the operator's language, plus optional raw output that is never
translated and sits behind a disclosure control.

## The state after a job

What the platform knows about a probe is a cache with a timestamp, refreshed
by a background pass once it is old enough - five minutes by default. A job
that changes a probe would otherwise be compared against a reading from before
it ran, and the comparison finds what the job has just resolved: a sensor
installed a minute ago reported as missing, a service just restarted reported
as down, a CA just placed reported as absent. The probe shows degraded for the
rest of the window, with an alert to match.

So a job ends by asking every probe it held how it left it. The probe answered
seconds ago, so this is one short round trip, and it happens after the job's
own result is recorded - a probe that has gone quiet delays nothing and fails
nothing.

If the probe cannot be asked right then - a host still restarting its service
is the common case - nothing is overwritten. The cached answer stays, and with
it the honest "last checked at", while the probe is marked for the next
background pass, which is a minute away rather than five. Writing "unreachable"
instead would trade a wrong warning for a wrong alarm.

Two jobs are outside this. `probe.unenroll` has nothing left to ask: the probe
is out of the inventory by the time it ends. And a newly enrolled probe has no
cached state at all rather than a stale one, so it shows as pending until the
first pass reaches it.

## Retrying

A retry creates a new job and links back to the original in the history.
For a rollout with recorded probe failures, **Retry failed probes** targets only
those probes. Probes that already succeeded keep their installed version.
If the rollout stopped before it recorded any failed probes, **Run again**
uses the original inputs, as it does for other kinds of jobs.

Retrying asks for the same permission as starting that kind of job, on top
of `job.retry`. An operator can repeat a rollout but not a certificate renewal
or a stack update an administrator started, and the interface shows the button
only to those who may use it. A stack update, a stack setup and a job whose
type a newer release no longer has cannot be run again; start them anew from
where they came from, which checks again whether that is safe right now.

Only a finished job can be retried.

## Cancelling

A queued job stops immediately: its steps show **skipped** and the log
records the cancellation. If a worker has already taken it, the job stays
**running** until the worker stops or finishes. A rollout checks for
cancellation before each probe and finishes the current SSH transaction.
Probes it never reached show **cancelled**. A reconciliation also checks
between its actions on one probe; a probe it stopped on partway counts
neither as done nor as verified. If the last probe was already in progress,
the rollout can still finish normally, and the job keeps that outcome.

## Reading a failure

The interface answers six questions, in this order:

1. What failed?
2. Which target?
3. At which step?
4. What is the likely cause?
5. What can be done about it?
6. What are the technical details?

If one probe fails, the page names it and shows its error, likely cause and
recommended action directly. If several fail, each gets a row with its own
message and advice. Expand the technical details to read the probe's original
response. An error without a known cause or action still shows its message.
