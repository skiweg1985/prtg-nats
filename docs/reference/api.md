---
title: REST API
role: developer
updated: 2026-12-23
---

# REST API

Everything lives under `/api/v1`, apart from the routes a probe calls (see
[Return channel](#return-channel)). The OpenAPI schema is served at
`/api/openapi.json`, and outside production there is a browsable version at
`/api/docs`.

## Authentication

A session cookie, set by `POST /auth/login`. It is HttpOnly, Secure and
SameSite=Lax; there is no token to attach to a request by hand.

```http
POST /api/v1/auth/login
Content-Type: application/json

{"username": "admin", "password": "…"}
```

`GET /auth/state` is the first call a client makes. It answers whether an
account exists at all, whether this caller is signed in, and who they are - so
the interface never guesses between the login screen, the setup wizard and the
application.

| | |
| --- | --- |
| `GET /auth/state` | account present, signed in, who |
| `POST /auth/setup` | create the first administrator with the host's `setup_code` - refused once one exists |
| `POST /auth/setup/restore/uploads` | [preview a runtime export](#restore-a-runtime-export) with the host's setup code |
| `POST /auth/setup/restore` | restore the installation instead of creating an administrator → job |
| `POST /auth/login` | sign in, sets the session cookie |
| `POST /auth/logout` | end the session |
| `POST /auth/change-password` | change one's own password, sets a fresh session cookie |

A session of an account that still has to change its initial password answers
every other route with `403 auth.password_change_required`. Only
`change-password`, `logout` and `state` work for it; `state` reports
`must_change_password: true` until the password is changed.

Repeated failures are throttled with a lockout that doubles per attempt; the
bounds are `login_max_attempts`, `login_lockout_base_seconds` and
`login_lockout_max_seconds` in
[the configuration reference](configuration.md#sign-in-throttling).

## Actions return a job

Anything that takes time answers `202` with a job to watch:

```json
{
  "job_id": "01JC…",
  "status": "queued",
  "events_url": "/api/v1/jobs/01JC…/events"
}
```

`events_url` is a server-sent event stream. It replays what has already
happened before switching to live, so a client that connects late loses
nothing. A client that lost the stream reconnects with `?after=<sequence>` of
its last line and gets the gap replayed the same way; the interface does this
with a backoff rather than leaving the log where it stopped.

## Endpoints

### System

| | |
| --- | --- |
| `GET /system` | site settings, NATS state, containers, certificates |
| `GET /system/capabilities` | what this installation can do |
| `GET /dashboard` | everything the landing page needs, in one request |
| `POST /system/setup` | initialise `runtime/` on a fresh installation → job |
| `POST /system/verify` | run the stack verification → job |
| `POST /system/backup` | JetStream backup → job |
| `POST /system/export` | archive `runtime/` → job |
| `GET /system/backups` | the archives in the volume, newest first |
| `GET /system/backups/{name}` | download one, audited |
| `POST /system/restore/uploads` | upload and preview a runtime export |
| `POST /system/restore/preview` | preview a runtime export already in `backups/` |
| `POST /system/restore` | confirm the preview and restore the installation → job |
| `POST /system/restart` | restart NATS → job |
| `GET /system/update` | which version is installed, and what the update channel offers |
| `POST /system/update/check` | ask the repository now instead of on the hour |
| `PUT /system/update/channel` | choose the update channel, then check it |
| `POST /system/update` | update to what the channel offers, or rebuild in place → job |

`GET /dashboard` is one call on purpose. A dashboard assembled from eight
parallel requests is eight chances to show a half-drawn page.

Its `setup` field is the first-setup checklist: `steps`, each with a `key`
(`sign_in`, `stack`, `prtg_core`, `probe_enrolled`, `probe_connected`,
`first_sensor`), a `state` of `done`, `open` or `unknown`, an `optional` flag,
a `detail` code saying why, and where it applies the `probe_id` and PRTG's
`object_url`. `completed_at` is set the first time a probe counts as
connected - `CONNECTED` in PRTG with an API token, otherwise confirmed as
registered and currently working - and is never cleared, so the milestone
steps stay `done` after a later outage. The answer to the first request that
sees the milestone writes it, in the `setting` table under `setup_checklist`.

The JetStream backup and the runtime export cover different things, and the
second one matters more: message data can be lost, a CA key cannot. The export
holds the CA and its key, the certificates, the accounts, the inventory, the
management SSH key and the database. Downloading one therefore needs
`system.restart` rather than `system.read` - the archive carries every NATS
password, so fetching it is a disclosure and is audited as one.

`GET /system/update` reports three commits rather than one version, because
they diverge in ways that matter: what the running image was built from, what
the checkout on the host is at, and what the channel offers. A checkout ahead
of the running image is `rebuild_pending` - somebody pulled without rebuilding -
and a repository that did not answer is `unreachable`, never `current`. An
image built without the `GIT_COMMIT` build argument reports `unknown` instead
of guessing.

`channel` is the update channel the installation follows: `stable` takes the
newest release tag `vX.Y.Z` on `main`, `preview` the newest tag including
test versions `vX.Y.Z-dev.N`, and `development` the tip of `dev`.
`remote_commit` is what the channel offers, `remote_version` the tag on it
(empty for `development`) and `branch` the branch the update moves. A channel
whose newest version does not contain the checkout - after a switch from
`development` to `stable`, usually - is `channel_behind`, not an update: the
update never goes back to an older version. An installation that never chose
a channel gets the one that keeps it where it is, derived once from the
checkout's branch: `main` becomes `stable`, anything else `development`.

It also reports when this installation was last updated from the interface, to
what, and by which job - a successful update ends by reloading the page, which
takes the log the operator was watching with it, and that id is the way back
to it. That is the question still open once the state reads current - an
installation is up to date either because it was updated an hour ago or
because nothing has changed in months. Empty on one that has only ever been
updated from the host, because nothing here recorded those.

The answer comes from a cache the background check refreshes hourly; the check
endpoint forces a fresh look. Both need `system.read`: the check asks the
repository with `git ls-remote` and fetches a new commit only into a private
ref, never moving the checkout.

`PUT /system/update/channel` takes `{"channel": "stable"}` and needs
`system.update`, like starting an update: the channel decides which code the
next update runs as root. It installs nothing. When the updater can run, the
new channel is checked at once and the answer is the same as
`GET /system/update`; until then a reading taken for the previous channel is
not reported as an update.

`release_notes` lists the `CHANGELOG.md` sections the offered commit has above
the installed version, newest first, each with its `version`, `title` and
Markdown `body`. The installed version is the one `running_version` names, or
the newest the checkout's changelog lists when the image carries no stamp.
The list is empty when no release lies in between - an installation that
follows `dev` usually moves past commits nobody released yet.

`installed_release_note` is the section of the installed version itself, in
every state, so the page can still show what an update brought once it is
done. It comes from the offered commit's changelog too, and is null when that
changelog does not name the installed version - a stable channel whose
release merged the test versions, for example.

`POST /system/update` takes an optional `mode`. The default, `update`, fetches
and fast-forwards the channel's branch to the offered commit before building,
and is refused with `channel_behind` when that commit does not contain the
checkout. `rebuild` builds and
replaces what the checkout already holds, fetching nothing and moving nothing -
for the state a `git pull` on the host leaves behind when nobody follows it
with a build. Its `fetch` and `checkout` steps are reported as skipped rather
than quietly counted as done.

Starting either needs `system.update`, held only by administrators: the
updater runs with the Docker socket, so whoever triggers one decides what runs
as root on the host. It is refused while any other job is queued or running -
a rollout interrupted by the restart comes back looking like a failure with no
way to tell where it stopped - and refused over a checkout with uncommitted
changes. The job detaches partway through and is completed by the process that
comes back up, so its status passes through `detached` on the way. See
[ADR 0007](../architecture/decisions/0007-update-the-stack-from-the-interface.md).

#### Restore a runtime export

All three `/system/restore` routes require `system.restore` (administrators
only). Send one `file` part as `multipart/form-data` to the uploads route, or
send `{"backup":"prtg-nats-runtime-20261215T120000Z.tar.gz"}` as JSON to
`POST /system/restore/preview`. Include `X-Requested-With: XMLHttpRequest`
on `POST /system/restore/uploads` to prevent cross-origin form submissions.
Both return `200` with the same shape:

```json
{
  "upload_id": "0123456789abcdef0123456789abcdef",
  "preview": {
    "archive": "prtg-nats-runtime-20261215T120000Z.tar.gz",
    "sha256": "…",
    "format_version": 1,
    "app_version": "v0.1.0",
    "git_commit": "abcdef0",
    "created_at": "2026-12-15T12:00:00Z",
    "schema_revision": "f3a8c61d2b47",
    "probe_count": 12,
    "account_count": 13,
    "web_user_count": 2,
    "ca_sha256": "…",
    "ca_differs": true
  }
}
```

Both web restore paths require an intact web database with at least one
active administrator. Preview checks the SQLite schema, integrity and foreign
keys. The API checks administrator access again before committing the swap.

`GET /auth/state` reports `restore_max_upload_bytes` even during first setup.
The limit applies to the whole upload, including the multipart headers.
`sha256` covers the compressed file. Both upload routes accept the optional
`X-Archive-SHA256` header with the expected hex digest. Stored exports are
checked against their `.sha256` file when present. `ca_sha256` covers the DER
certificate, as for enrolment invitations. Unknown values are `null`, including
the format and build of exports without a manifest. `ca_differs` is `null` if
there is no readable local CA. The ID selects the exact files inspected,
expires after one hour and is invalidated by another preview or an API restart.

Send the ID and the exact archive name to `POST /system/restore`:

```json
{
  "upload_id": "0123456789abcdef0123456789abcdef",
  "confirmation": "prtg-nats-runtime-20261215T120000Z.tar.gz"
}
```

The response is `202` with `job_id`, `status: "detached"` and `events_url`.
Expect the API and proxy to disconnect. The API takes a safety export on
restart, switches the runtime with NATS stopped and records `system.restore`
in the restored database. Archived sessions and pending jobs are invalidated.
Sign in again with an account from the export to read `GET /jobs/{job_id}`.
On failure the API puts the previous files back and reports `restore.failed`
on the original job. See [Restore](../guides/operations.md#restore).

On a rebuilt host, `prtg-nats setup` creates a temporary CA and prints a
setup code. While `/auth/state` reports `setup_required: true`, use
`POST /auth/setup/restore/uploads` and `POST /auth/setup/restore` with the
same bodies and an `X-Setup-Code` header on **both** requests. No session is
needed. Preview checks the code without claiming it. Applying the export
reserves the code until the restore succeeds or rolls
back. Success replaces the new CA, consumes the code and brings the browser
back to sign-in. Poll `/auth/state` after the restart; the job stream itself
requires a session.

| HTTP | Code | When |
| --- | --- | --- |
| 401 / 403 | `auth.authentication_required` / `auth.permission_denied` | missing session or permission on a system route |
| 403 / 429 | `auth.setup_code_invalid` / `auth.account_locked` | unavailable, expired or incorrect code; repeated failures from one address |
| 404 | `common.not_found` | unknown backup or expired preview |
| 409 | `common.conflict` | setup already complete, busy installation or database outside `runtime/web.db` |
| 413 | `restore.too_large` | [upload, member or extraction limit](configuration.md) exceeded |
| 422 | `common.validation_failed` | invalid request or wrong confirmation |
| 422 | `restore.invalid_archive` / `restore.unsupported_version` | unsafe or incomplete archive, missing active administrator, invalid database, unsupported format or unknown migration |
| 422 | `restore.checksum_mismatch` / `restore.jetstream` | SHA-256 mismatch or a JetStream volume backup instead of a runtime export |
| 503 | `docker.unavailable` | no Docker socket for the restart |

### Probes

| | |
| --- | --- |
| `GET /probes` | the table, entirely from cached state |
| `GET /probes/{id}` | detail with sensors and deviations; `inventory.prtg_object_id` is the PRTG link |
| `PATCH /probes/{id}` | display name, notes, labels, fallback registration in PRTG |
| `POST /probes/{id}/refresh` | ask this probe now, synchronously |
| `GET /probes/{id}/status` | path, system and MPP service, asked live - see below |
| `GET`/`PUT /probes/{id}/desired-state` | what should be true - no UI, for automation |
| `POST /probes/{id}/reconcile?dry_run=true` | the plan, before anything runs |
| `POST /probes/{id}/sensors/{name}/remove` | remove one sensor → job |
| `DELETE /probes/{id}` | unenrol the probe → job |
| `GET /probes/{id}/access-key` | the PRTG access key, audited |

Two deviation kinds cover states a green job hides: `interface_missing` (a
sensor that needs a wireless interface is installed and the probe holds none
for it) and `helper_inactive` (the sensor's privileged helper socket is not
listening). Neither joins the automatic reconciliation plan - reserving an
interface is a decision about a specific interface, and an inactive helper
wants a look rather than a blind redeploy. Every deviation also carries
`remediation`, a token naming the fix.

`values` lists every aspect that differs as `{aspect, expected, actual}`, in
the order the comparison checks them; `expected` and `actual` on the deviation
repeat the first entry. `aspect` is a token the interface translates -
`service`, `ca_sha256`, `trusted_ca`, `probe_name`, `sensor_version`, `script_sha256`,
`helper_sha256`, `helper_state`, `tool_name`, `tool_version`,
`tool_min_version` (a system tool, where `expected` is a minimum),
`tool_platform`, `tool_source`, `tool_path`, `tool_compatible` (`true` or
`false`, `null` when the probe did not say), `tool_sha256` and
`tool_unsupported` (`actual` is the platform no approved source exists for).
The tool aspects appear only when the tool decided the finding: a sensor whose
own version is behind, or whose script or helper digest differs, lists those
instead. The values are raw: versions, paths, names and 64-character digests,
never a sentence. Sensor deviations carry `params.version`, the version the sensor is
meant to have, and `params.tool` when the sensor has a tool.

`profile_missing` reports an assignment that outlived what it points at:
`params.sensor` and `params.variant` for a variant, `params.endpoint` for an
endpoint. A rollout skips such an assignment, so the deviation is `info` and
joins no plan.

Each row of `GET /probes` carries `prtg`. The detail returns the same object
as `prtg` and `summary.prtg`. Neither endpoint waits for the PRTG core.

`GET /probes/traffic` requires `probe.read`. Each open NATS connection for
an enrolled account reports `account`, `session`, `to_hub` and `from_hub`.
The last two are cumulative message counts from the broker's perspective:
incoming from the probe and outgoing to it. Compare only matching sessions
in consecutive samples. A missing record or unavailable monitoring yields no
traffic estimate for that session. The query inspects up to 4096 open NATS
connections; direct PRTG core sessions are outside its scope.

| Field | Meaning |
| --- | --- |
| `source` | `api` when a core URL and token are configured, `manual` otherwise |
| `state` | With `api`: `connected`, `pending_approval`, `disconnected`, `not_found`, `ambiguous` or `unknown` (no observation yet). With `manual`: `registered` or `not_registered` |
| `object_id` | The linked PRTG object id as a string, or `null` |
| `object_url` | `{web_url}/probe.htm?id={object_id}`, or `null` without the API or link |
| `checked_at`, `stale` | UTC time of the last successful observation, or `null`. `stale` becomes true when the observation is older than three sync intervals |
| `last_attempt`, `last_attempt_at` | Result of the latest periodic read (`ok`, `unreachable` or `rejected`) and its UTC time. Both are `null` before the first attempt since startup and for `manual` |
| `registered_at`, `registered_by` | Time and account for the fallback registration. Both are `null` for `api` or without a registration. An automatic registration has no account |

A failed read leaves `state` and `checked_at` intact. Only `CONNECTED` and
`PENDING_APPROVAL` map to `connected` and `pending_approval`; other connection
states, including `PROBE_DISCONNECTED`, count as `disconnected`. The dashboard
excludes platform states `pending` and `enrolled` from `probe_prtg_missing`.
It counts the remaining probes unless their PRTG state is `unknown`,
`connected` or, in manual mode, `registered`.

`PATCH /probes/{id}` still accepts `prtg_registered`. `true` records who
marked the probe and when, `false` clears the registration and omitting it
keeps it. A prtgmpprobe 4.x probe that reports a session with the PRTG core
(`core_session` below) sets a missing registration automatically. The summary
keeps `prtg_registered` and the detail keeps `prtg_registered_at` and
`prtg_registered_by` for clients that read the fallback directly.

Actions go through `POST /probes/actions/{action}` with a body of
`{"probe_ids": [...]}` - one job holding one lock per probe, the shape a
sensor rollout already uses. A single id is a legitimate selection; the
per-probe twin routes (`/probes/{id}/validate` and friends) are gone, they
did the same thing under a second path. **Breaking** for callers of the old
paths; already-queued jobs keep running, the worker reads both payload
shapes:

| | |
| --- | --- |
| `POST /probes/actions/refresh` | ask a selection now → job |
| `POST /probes/actions/validate` | → job |
| `POST /probes/actions/install-ca` | → job |
| `POST /probes/actions/trusted-cas` | change which outside CAs a selection's hosts trust → job, [see below](#trusted-cas) |
| `POST /probes/actions/helper-update` | renew the helper on a selection → job |
| `POST /probes/actions/mpp-upgrade` | upgrade the probe package on a selection → job |
| `POST /probes/actions/mpp-migrate` | move a selection from prtgmpprobe 3.x to 4.x → job |
| `POST /probes/actions/configure` | roll the configuration out → job |
| `POST /probes/actions/reconcile` | execute the plan, never a preview → job |

Each takes the permission its single-probe route takes. Every id is resolved
before the job exists, so an unknown one fails the request with `404` and
nothing has run. One probe that cannot be reached does not take the rest of the
selection with it: the job records an outcome per probe, finishes
`partially_successful` and carries `succeeded` and `failed` in its result. A
selection of exactly one behaves like the single-probe route - it fails with
that probe's own error code rather than with a count.

`POST /probes/actions/refresh` is a job where `POST /probes/{id}/refresh` is
synchronous. One round trip is worth holding a request open for; a dozen over
SSH is not.

`GET /probes/{id}/status` asks the probe with the helper's `probe-status`
(helper 23) and stores nothing. The platform passes the NATS address and,
where `PRTG_CORE_IP` is set, the core's probe adapter; the probe measures the
one its installed package dials, the core for prtgmpprobe 4.x and NATS for
3.x, over the path it uses right now. The answer has three parts: `path` (the
target, `reachable`, `rtt_ms`, the overlay's mode and tunnel, `via_hub`, and
the watcher's last look at the direct path in `direct_ok` and
`direct_checked_at`), `system` (OS, uptime, load, memory, disk, temperature,
clock) and `service` (state, how long it has run, restarts, memory, and the
last journal lines with their syslog priority). A field the probe cannot
report is `null`. A helper below 23 answers `probe.helper_outdated`.

For prtgmpprobe 4.x, `service.core_session` says whether the PRTG core let
the probe in, read from what the service logged since it last started (helper
25): `up` for a session, `refused` when the core dropped the probe during its
authentication - the access token is not entered in PRTG or the probe not
approved - `down` for no session for another reason, `none` before the first
attempt. `core_session_at` is when the journal last said so. Both are `null`
on 3.x, which talks to NATS and never learns whether PRTG accepted it, and on
older helpers. The access token prtgmpprobe 4.x logs at start is masked in
the journal lines, down to the probe id.

`GET /probes` never contacts a probe. An unreachable host must not make the
list slow, and every row reports its own freshness.

Every successful management call records the address that answered, kept as
observed state with its time rather than in the inventory - see
[ADR 0011](../architecture/decisions/0011-a-probe-is-reached-by-identity-not-by-address.md).
`GET /probes/{id}` reports it as `management_route` with `host`, `via`
(`tunnel` for the overlay address, `site` for any other), `observed_at` and
`stale`, which follows the same window as the rest of the observed state; it
is `null` until management has reached the probe once. `nats_route` is
`tunnel` or `direct` from the overlay peer's last state, and `null` where that
state does not tell - a tunnel without a handshake, or one never asked. The
summary in `GET /probes` carries `managed_over_tunnel`, true while the last
answer came over the tunnel and is not stale.

In `GET /probes/{id}`, `observed.observed_at` dates the last state check,
including a failed attempt (`observed.reachable` is `false`). A failed check
does not advance `management_route.observed_at`. A successful live request
to `GET /probes/{id}/status` can update the route but does not replace the
cached state check.

For prtgmpprobe 4.x, `observed.prtg_identity` is the access token the probe
signs in to PRTG with, `<probe id>:<public key>`, as its last state check
read it with `probe-admin-tool identity show`. It holds no secret and is
returned without a reveal step. It is `null` on 3.x, on a probe without an
identity and on helpers below 27.

`GET /probes/{id}` also carries `return_channel`, the probe's channel back to
the platform ([ADR 0013](../architecture/decisions/0013-probes-report-back-over-a-channel-of-their-own.md)):
`last_contact_at`, `buffer_bytes` and `buffer_limit` from the probe's last
batch, `gap_count` and `last_gap_at` from the gap records it delivered,
`observed_at`, `certificate_expires`, `certificate_issued_at` and `service`
from its last `probe-info`, `certificate_expired`, and `silent`. It is
`null` for a probe that has neither delivered nor reported a certificate;
the delivery fields stay `null` until the first batch arrives. The summary
carries `channel_silent` and `channel_certificate_expired`.

Besides what sensors write, the probe sends an empty batch as a heartbeat at
least every five minutes. A channel falls silent once nothing arrived for
`PRTG_NATS_WEB_PROBE_CHANNEL_SILENCE_MINUTES`, counted from its last delivery
or, for a probe that never delivered, from `certificate_issued_at`. A probe
on a helper older than version 13 reports no issue time and sends no
heartbeat, so it only falls silent after it delivered once. The inventory
sync then raises the alert `probe.channel_silent` and queues a repair
(`trigger` `system`); a probe that reports an expired certificate gets one
without waiting for the silence. At most one automatic repair per probe
every six hours, and none for a probe management cannot reach.

| | Permission | |
| --- | --- | --- |
| `POST /probes/{id}/return-channel/repair` | `probe.update` | repair the return channel → job `probe.channel_repair` |

The repair asks the probe for its channel state first. A missing or expired
certificate, or a service that runs while no delivery arrived for a
heartbeat window (six minutes), gets a new certificate through the
`install_return_channel` step, which rewrites and restarts the service as
well. A stopped service with a valid certificate, or a probe that still
delivers, keeps its certificate and has its service rewritten and restarted
through `channel-service`. Both write the current interface address and
buffer size into the probe's `channel.env`. Audited as
`probe.channel_repair`.

The route is recorded for the calls the web platform makes. A call from the
shell tooling still updates the inventory's cached address when the probe
has moved, but leaves this record as it was, so after shell-only work
`management_route` can be older than the last contact.

`GET /probes/{id}/access-key` answers with `nats_username` and `access_key`
and takes `credential.read`. It is the only endpoint that returns the value:
`GET /probes/{id}` reports `access_key_present` and nothing more, and job logs
mask it like any other secret. Every call is recorded as `credential.reveal`,
so the trail says who looked and when - never at what.

Every probe reports `helper_version` and `helper_outdated`. The latter is true
when the reported version is below `CURRENT_HELPER_VERSION`;
`MINIMUM_HELPER_VERSION` separately marks the protocol compatibility boundary.
`POST /probes/{id}/helper-update` sends the helper the platform ships, signed
with the key in `runtime/private/`; the probe verifies it before it replaces
anything. A probe that reports no version at all predates signed updates,
carries no key to verify against and answers this endpoint with
`probe.helper_outdated` - it has to be enrolled once more over the bootstrap
path. See
[ADR 0006](../architecture/decisions/0006-signed-helper-updates.md).

The summary also carries `package_update`: the newest `prtgmpprobe` version
any enrolled probe of the same platform reports, installed or offered by its
package cache, when it is newer than the one this probe has - `null`
otherwise. Versions are ordered the way dpkg orders them, epoch and `~`
included; Debian and RPM versions are never compared with each other. `POST /probes/actions/mpp-upgrade` acts on it,
and takes `"finish_pending": true` beside `probe_ids` to complete an
interrupted system update first - without it, such a probe fails with
`probe.package_operations_pending`. The job renews an older helper, upgrades the package from the Paessler
repository, restarts the probe service and fails when the service does not
come back. A probe already on the newest version is logged as current, not as
a failure. The upgrade stays within the probe's major version.

`POST /probes/actions/mpp-migrate` moves 3.x probes to `prtgmpprobe` 4.x and
keeps their probe id. It takes `"check_only": true` to let each probe connect
to the PRTG core once without changing the installed probe package, and
`"finish_pending"` as above. The core address is `PRTG_CORE_IP`, or the host of
the stored PRTG core URL; with neither the job fails with
`probe.migration_core_missing`. The job result carries `state` (`checked`,
`migrated` or `current`), `protocol`, `via` (`direct` or `tunnel` for a
known adapter route, `unknown` if lookup fails, `none` if already current) and
`identity`, the access token to enter in PRTG. A probe service that is not
running afterwards is logged, not failed: a 4.x probe is refused until its
token is in PRTG.

Helper 29 uses the route for the successful transport and adapter port,
including a tunnel already in use before the first attempt. For an active
overlay predating the core route, the check temporarily adds the hub's
`PRTG_CORE_IP` to the peer and routing table. The move persists it. The job
updates older helpers automatically, including for a check. A tunnel-only
probe without a valid `PRTG_CORE_IP` fails with `probe.tunnel_core_missing`
before the helper runs. A core URL alone does not configure the tunnel.

`DELETE /probes/{id}` removes the management access and the inventory; the
probe keeps running and stays connected - but its NATS account always goes:
it was created by the enrolment, so the retirement takes it back. Two query
parameters clear what is otherwise left on the host, each with its own
permission and its own step in the job:

| Parameter | What it adds | Permission |
| --- | --- | --- |
| `remove_sensors=true` | every sensor the inventory or the probe knows of | `sensor.remove` |
| `uninstall_mpp=true` | the `prtgmpprobe` package, its configuration with the NATS CA, and the Paessler package source | `probe.update` |

The order is fixed and not negotiable: sensors and the probe software both
need the management channel, so they run before it is revoked, and a failure
in either aborts the job with the access still in place - a probe that could
not be cleaned up has to stay reachable. The account goes last, because the
server refuses to delete one an inventory still points at. The last remaining
account is the one exception: it is kept, with a warning in the job log,
because a server without any account refuses its own reload. Re-enrolling a
retired probe therefore hands it a fresh account and with it a new PRTG
access key.

`uninstall_mpp=true` decides how the host comes back. Nothing but the
bootstrap script installs the package, so taking that host on again means a
fresh invitation and the one-liner on its console - see
[Enrolling a probe](#enrolling-a-probe) below.

### Name in PRTG

Every request to PRTG is a `GET`. The name and candidate endpoints read the
core directly. The periodic status sync reads the list once for all probes.

| | Permission | |
| --- | --- | --- |
| `GET /prtg/settings` | `system.read` | `core_url`, effective `web_url`, `token_configured`, `ca_bundle_configured` - never the token |
| `PUT /prtg/settings` | `system.settings` | `core_url`, `web_url`, `token`, `clear_token`, `ca_bundle`, `clear_ca_bundle`. Omitted values stay as they are. Audited as `prtg.settings.update` with URLs and flags only |
| `GET /prtg/probe-names` | `probe.read` | the name in PRTG of every linked probe, from one request to the core |
| `GET /probes/{id}/prtg-name` | `probe.read` | this probe's name in PRTG, read by its object id |
| `GET /probes/{id}/prtg-link/candidates` | `probe.update` | PRTG probes not yet linked to another probe here, and `suggested_object_id` where exactly one has the enrollment name |
| `PUT /probes/{id}/prtg-link` | `probe.update` | `{"object_id": "2041"}` - checked against PRTG and against the other links, then stored in the inventory. Audited as `probe.prtg_link` |
| `DELETE /probes/{id}/prtg-link` | `probe.update` | remove the link. Audited as `probe.prtg_unlink` |

`core_url` requires HTTPS. `web_url` accepts HTTP or HTTPS and is used only
for browser links. It defaults to the HTTPS address of the core host without
its API port or path. Send `null` or an empty string to reset an override.

Changing `core_url` clears cached observations. Changing the host or port of
an existing core also clears all links and previously declined object ids.
Each removed link generates a `probe.prtg_unlink` audit event. The next sync
matches probes by name on the new core. Changing only the token, CA bundle
or `web_url` preserves links and declined ids. Clearing `core_url` also keeps
them until you configure a different host or port.

The sync links a probe automatically when its enrollment name identifies one
unlinked probe here and one available object in PRTG. It records
`probe.prtg_link` as `system`. Duplicate names on either side give
`ambiguous`. No match gives `not_found`. A linked id missing from PRTG also
gives `not_found` and stays linked.

`DELETE` resets the status to `unknown` until the next sync and prevents
automatic linking to that object for this probe. A manual `PUT` clears only
the selected id from the declined list and updates the status immediately.

A name answer carries `state`, `object_id`, `enrollment_name`, `name_in_prtg`,
`status_in_prtg` (PRTG's own word for the probe's connection, such as
`CONNECTED` or `PENDING_APPROVAL`) and `differs`. When the name is unknown,
the endpoint returns 200 with one of these states: `not_configured` (no core
URL or no token), `not_linked`,
`unreachable` (no answer, TLS failed, or an unexpected answer), `rejected`
(the core refused the token) or `not_found` (PRTG has no probe with that id
any more). The list carries one `state` for all names, since one request
answers it.

Linking refuses an id PRTG does not know with `prtg.object_not_found` (422)
and an id already linked to another probe with `prtg.object_id_taken` (409,
`params.probe` names it). The candidates and the link need a configured core
and answer `prtg.not_configured`, `prtg.unreachable` or `prtg.rejected`
otherwise. Why probes are linked by object id rather than found by their
probe id: [PRTG core](configuration.md#prtg-core).

### Enrolling a probe

A probe enrols itself. The platform mints a single-use invitation and returns
the command to run on the host; the host installs the restricted management
access and reports back. No administrator password of the target ever passes
through this API, and nothing outbound happens until the host has answered.

| | |
| --- | --- |
| `POST /probes/enrollment/tokens` | mint an invitation, returns the command |
| `GET /probes/enrollment/tokens` | invitations that could still be used |
| `GET /probes/enrollment/tokens/{id}` | one invitation, open or spent |
| `DELETE /probes/enrollment/tokens/{id}` | revoke one |
| `GET /probes/enrollment/mpp4` | whether a new probe should start on `prtgmpprobe` 4.x |

`mpp_major` (`3` or `4`, default `3`) chooses the generation a new probe is
enrolled with, and comes back on every invitation. For `4` the bootstrap
registers only the Paessler repository, whatever `install_package` says and
also next to a package that is already installed. It refuses a system other
than Debian 12+ or Ubuntu 24.04+ before it changes anything, and a host whose
architecture the repository offers no 4.x for; the job then fails with
`probe.package_missing` before the inventory is written. Otherwise the job
creates no NATS account and no access key, checks the probe's own way to the
PRTG core's probe adapter with a throwaway copy, installs exactly the 4.x
release it checked and provisions it with `probe-admin-tool provision`, under
the probe name resolved as for 3.x: the invitation's, else the inventory's.
That name goes into the inventory too; a probe already configured on 4.x
keeps the name it has. It needs probe helper 28. Without `PRTG_CORE_IP` or a
PRTG core URL the invitation is refused with `probe.migration_core_missing`.

A host whose probe id PRTG may already list is never provisioned afresh,
since it would turn up in PRTG as a second probe. One that runs a 3.x probe is
refused with `probe.runs_mpp3` before anything is written: it is enrolled on
3.x and moved. A 3.x `config.yaml` left beside an unconfigured 4.x, or
without a package, is refused with `probe.mpp3_config_left`; the move to 4.x
finishes such a host with the id from that file. The helper also refuses an
identity key of 4.x without its configuration. A failed provisioning moves
what it wrote - configuration and a key it made - aside into
`/var/lib/prtg-nats-probe-state/mpp4-failed/` rather than deleting it, so the
job can simply be run again.

The job result carries `mpp_major`, and for 4.x `package_version`,
`protocol`, `via`, `service` and `identity`, the access token to enter in
PRTG; the probe id in the inventory is the one in that token.

`GET /probes/enrollment/mpp4` needs `probe.create`. It connects from this
host to the core's adapter on port 23563 the way a probe would, with the same
address, server name and CA, and answers `adapter` - `ready`, `unreachable`,
`untrusted`, `unconfirmed`, `not_configured` or `tunnel_unconfigured` - with
`adapter_details`,
`core_address`, `server_name`, `trust` (`ca_bundle` or `system`),
`overlay_routes_core` and `recommended_major`. That is `4` only when the
handshake verified and the overlay is on with an endpoint and `PRTG_CORE_IP`,
so every probe has a way to the adapter through this host; otherwise `3`.
When new probes must use the tunnel and `PRTG_CORE_IP` is missing, the
adapter state is `tunnel_unconfigured`. A 4.x invitation is then refused
with `probe.tunnel_core_missing` (HTTP 409).
An explicit `overlay_bootstrap` also forces tunnel mode, even on an `auto`
site. It requires `overlay_routes_core` for 4.x regardless of the adapter
check from the server.

The creation response for both probes and iperf endpoints carries two SHA-256
values. `ca_fingerprint` identifies the CA certificate (DER). It matches the
CA's `sha256` in `GET /certificates` and the `ca_sha256` a probe reports when
it has that CA installed. The invitation's `ca_sha256` is the checksum of the
PEM file, which `sha256sum` verifies in the command before the first HTTPS
request.

The token is in the creation response and nowhere else - only its SHA-256 is
stored, the same way sessions are kept. One open invitation per account:
minting a second one for the same `nats_username` is refused with a conflict
until the first is revoked or expires, because two of them redeemed on two
hosts would overwrite each other's inventory under one name.

`expected_host` is optional, and the interface no longer sends it: without it
the address the host reports from is used, and a probe on the overlay corrects
it on its next contact
([ADR 0011](../architecture/decisions/0011-a-probe-is-reached-by-identity-not-by-address.md)).
The interface sends the account name as `probe_name` unless a different PRTG
name is given. Either way an address that another probe already claims
is refused with `probe.host_already_enrolled`, because the management access
belongs to the host and retiring one entry would revoke it for both.

`overlay_bootstrap` is for a probe that cannot reach this platform at all - a
site with no site-to-site tunnel. It needs the overlay to be on, and is
refused otherwise. The rendered script then builds the tunnel before its first
request, and carries the probe's private WireGuard key to do it, so the script
is a credential rather than a command
([ADR 0010](../architecture/decisions/0010-enrolling-a-probe-over-the-tunnel.md)).
The creation response then carries `setup_steps`: the commands to run on the
probe before `command` works, each with a `key` the interface turns into a
heading and a `carries_secret` flag. `command` itself stays the ordinary
one-liner, addressed by IP. The peer is reserved when the invitation is minted
and given back when it is revoked, redeemed or expires. The mode is `on` regardless of the site default:
`auto` would leave NATS off the tunnel until three checks a minute apart have
failed, and this probe has no direct path for those checks to find.

Watch a pending enrolment on the single invitation, not on the listing. The
callback below redeems the invitation and writes the `job_id` it started in
one request, so the record leaves the listing at the same moment it names the
job - and `job_id` is the signal that the host has reported in and there is a
job to follow. A spent invitation stays readable by id, with `redeemed_at`,
`revoked_at` and the job; the token never appears again either way.

These three are reached by the host being enrolled, which has no session:

| | |
| --- | --- |
| `GET /enroll/{token}/bootstrap.sh` | the rendered script, no auth |
| `GET /enroll/{token}/asset/{name}` | one of a fixed set of scripts, no auth |
| `POST /enroll/{token}/callback` | the host reports in, no auth |

The token is the whole authorisation, which is why it is single-use, expiring
and revocable. Fetching the script does not spend it - a run that fails
halfway has to be retryable - and the callback does. An invitation that is
unknown, expired, spent or revoked answers the same `enrollment.token_invalid`
either way: the caller is unauthenticated, and a distinct "expired" would
confirm that the token existed.

For both probes and iperf endpoints, concurrent callbacks with the same token
start just one job. The other callbacks get `404 enrollment.token_invalid`.
If the platform cannot queue the job, the invitation remains usable until it
expires or is revoked. Revoking a spent invitation does not cancel the job.

The callback reports `package_installed`, and `package_error` when that is
`false` - the tail of what the installer said, so the reason survives the
console it was printed on. The bootstrap reports back either way: the
management access is in place by then, and a host that stayed silent about a
failed package would be harder to help, not easier.

Enrolment installs no package. It arrives with the bootstrap script and with
nothing else, so a host without it is refused with `probe.package_missing`
before the inventory is written, carrying `package_error` as its detail. The
same refusal guards every configuration - enrol, configure, reconcile and
rotate alike - because without the package there is no `prtg.mpprobe.service`
to restart and the transaction can only fail. This is the state a retirement
with `uninstall_mpp=true` leaves behind: the way back is a fresh invitation,
not another run of the same job.

After activation the job checks for the probe's account in the open NATS
connections before committing. If monitoring cannot confirm the connection
within 30 seconds, the job requests a rollback and reports
`probe.nats_unconfirmed`. A failed rollback leaves `pending_transaction` in
the inventory. The next configuration job resolves that transaction before
staging a new one. Helper 26 recognises the last commit or rollback by id,
so a lost reply does not undo a successful password change. Rotation on an
enrolled probe requires this support and otherwise returns
`probe.helper_outdated` before changing the account.
A probe on prtgmpprobe 4.x connects to the core directly and
refuses NATS configuration before staging.

The reverse proxy publishes these under `/enroll/*` and rewrites them onto the
API prefix. That URL is typed into a one-liner and lands in runbooks, so it
carries no API version.

### Setting up an iperf measurement endpoint

Three ways in, because the topology decides which one is possible. All three
write the same record, so everything downstream treats the result identically.

| | |
| --- | --- |
| `POST /iperf-endpoints/host-keys` | read a host's SSH keys, without signing in |
| `POST /iperf-endpoints` | → job: sign in once and install the access |
| `POST /iperf-endpoints/register` | record one somebody else operates |
| `POST /iperf-endpoints/{name}/adopt` | → job: mark a shell endpoint as external or verify existing management access |
| `POST /iperf-endpoints/{name}/rotate` | → job: new password, carried to the probes |
| `PUT /iperf-endpoints/{name}/credentials` | → job: store a foreign password and refresh its current holders |
| `POST /iperf-endpoints/{name}/deploy` | → job: hand the credentials to named probes |
| `POST /iperf-endpoints/{name}/revoke` | → job: take them off named probes |
| `DELETE /iperf-endpoints/{name}` | → job: take it off the probes and its host |

`deploy` and `revoke` both take `{"probes": ["mpp-berlin", …]}` and need
`sensor.deploy`, not `iperf.manage`: they write a credential to a probe, or
take one away, rather than change the endpoint. A name that is not enrolled is
refused rather than skipped, so a typo does not become a job that quietly did
less than it was asked. What they write is the same assignment a sensor rollout
reads, which is why a probe revoked here does not get the credentials back with
the next deployment.

**Push** is the usual way and the only one that works when the endpoint cannot
reach this installation - which is most of the time for a host on a public
address while the platform sits on an internal network. It needs the reverse to
be true, and that is not an extra demand: the management channel is SSH from
here to there, so an endpoint this platform cannot reach could not be managed
at all.

The host keys come first and separately. `POST /iperf-endpoints/host-keys`
opens a connection without signing in - what `ssh-keyscan` does - and returns
the keys with their fingerprints. Those keys go into `POST /iperf-endpoints`
as `host_keys`, where they are pinned *before* the sign-in: that is what makes
the acceptance count for anything, and it is why the field is required. The
scan is the one route that makes this server talk to an address a caller names,
so it takes `iperf.manage` rather than `iperf.read`.

The administrator credentials are in the request body and go no further. They
never enter the job payload, which is a row in the database, and never the log;
they are handed to the worker out of band and taken once, when the job starts.
A password or a private key is required - one of the two, not both.

**Shell endpoints** report `managed: false` and `takeover_required: true`
until an operator chooses how to manage them. `ssh_port` defaults to 22.
Both password actions return `409 iperf.access_unverified` in this state.
Removal leaves the host alone. Adoption requires `iperf.manage`:

- `POST /iperf-endpoints/{name}/adopt` with `{"mode":"external"}` marks the
  endpoint as external without contacting it.
- With `{"mode":"verify","ssh_port":22}` the job uses the existing SSH
  host pin and management key. It checks the helper's `endpoint-info` reply
  against the saved measurement user, port and public key digest.
- To install the helper, use the regular push request with `takeover: true`
  and the existing name, host, measurement port and user. This runs the same
  check after installing management access, skipping `endpoint-setup`.

Successful adoption clears `takeover_required`. Only a successful check sets
`managed: true`. No adoption path replaces the measurement password, public
key or probe assignments.

**Registration** covers an endpoint somebody else operates. No job, nothing
installed, nothing reached: the record is the whole of what this platform has.
Credentials are all or nothing - a user name needs both its password and the
endpoint's public key, or every sensor run would fail on credentials it cannot
use. Such an endpoint reports `managed: false`; `DELETE` only forgets it.

The operator of a foreign endpoint changes its password on that host first.
The authenticated action below then replaces only the protected copy held by
this platform and refreshes every probe already assigned to the endpoint:

```http
PUT /api/v1/iperf-endpoints/provider/credentials
Content-Type: application/json

{"password": "…"}
```

The password must not be empty. Because runtime records and probe profiles are
line-based, leading or trailing whitespace and line, paragraph or control
characters are refused rather than stored in a changed form.

It needs `iperf.manage`, refuses a managed endpoint with `409`, and does not
contact the foreign host. The existing user name and public key are preserved.
The password is write-only: it is handed to the worker outside the persisted
job payload and appears in neither the response, audit record nor job log. The
job updates the endpoint profile and reconciles the `default` alias on every
current holder. Its result names `succeeded` and `failed` probes, so one
unreachable probe produces a partial success rather than hiding the rest.

**Rotation** sets a new password and carries it to every probe holding this
endpoint, in one job. The second half is not a follow-up somebody might skip:
from the moment the endpoint accepts the new password, every probe still on the
old one is locked out, so refreshing them is the repair of the state the
rotation just created. The stored public key survives it - the endpoint's key
pair is untouched by a credential change, and losing the copy would cost every
probe the ability to encrypt what it sends.

**Removal** goes in the only order that strands nothing: the probes lose the
credentials, then the endpoint stops accepting them, then the access that did
the work removes itself, then the record goes. Reversed, a failure halfway
would leave sensors measuring against a host that refuses them with no way left
to tell the probes. Each step tolerates a host that has already gone - a
machine decommissioned last week still has a record here, and refusing to clean
that up would be a record nobody can remove. `?keep_service=true` forgets the
endpoint here and leaves the iperf3 service running. The package is never
uninstalled; something else on that host may be using it.

**Invitation** is the third way: the endpoint fetches a bootstrap script and
reports in, exactly as a probe does. It needs this platform to be reachable
from there, so it fits an endpoint on the same network - and in exchange no
administrator credential passes through this API at all.

| | |
| --- | --- |
| `POST /iperf-endpoints/enrollment/tokens` | mint an invitation, returns the command |
| `GET /iperf-endpoints/enrollment/tokens` | invitations that could still be used |
| `GET /iperf-endpoints/enrollment/tokens/{id}` | one invitation, open or spent |
| `DELETE /iperf-endpoints/enrollment/tokens/{id}` | revoke one |
| `GET /enroll/{token}/iperf-bootstrap.sh` | the rendered script, no auth |
| `POST /enroll/{token}/iperf-callback` | the endpoint reports in, no auth |

The invitation path is the third way onto the endpoint list, for a host this
platform cannot reach over SSH - behind NAT or a firewall. The interface
offers it as *By invitation* on the iperf page; the host only has to reach
this platform once, with the command from the creation response.

`name` is required and has to be free: it is also the profile name the
credentials carry on every probe, so two endpoints under one name would
overwrite each other's credentials on every probe measuring against both. A
name already registered is refused with `common.conflict`.

`ssh_source_cidr` names the network the endpoint will accept this platform
from. It falls back to `IPERF_SSH_SOURCE_CIDR`, and an invitation with neither
is refused - see
[Management channel](configuration.md#management-channel) for why there is no
default. A bare address gains its host prefix; host bits inside a prefix are
refused rather than masked away, because masking would widen the rule beyond
what was typed. Several networks are allowed, separated by commas.

Nothing secret is in the rendered script, unlike the probe's relationship to
its own: fetching it does not spend the invitation, so it stays readable for as
long as the token lives. The endpoint's password is generated when the job
runs and travels over the management channel.

Use the matching route to revoke an invitation. The iperf route returns `404`
for a probe invitation and vice versa.

Each kind of invitation serves only its own script. A probe's token is refused
at `iperf-bootstrap.sh` and an endpoint's at `bootstrap.sh` - the probe
bootstrap installs a management user with the probe's rights, which on a host
that only measures would be rights nobody decided to grant.

The job that follows asks the endpoint about itself, sets it up, and only then
writes `runtime/iperf/NAME.env` and `NAME.pem` - the same files
`./prtg-nats iperf-server` has always written, so an endpoint set up from the
browser is one the command line can deploy, show and revoke. A failure before
the record is written leaves nothing behind; the way back is to enrol again,
which sets a fresh password.

### Sensors and deployments

| | |
| --- | --- |
| `GET /sensors` | the catalogue read from `sensors/` |
| `GET /sensors/{name}` | files, checksums, who runs it at which version |
| `POST /sensors/{name}/render-parameters` | the line to paste into PRTG |
| `GET`/`POST /deployments` | rollouts and their outcome per probe |
| `GET /deployments/{id}` | one rollout with its per-probe result |
| `POST /probes/{id}/sensors/{name}/recover` | recover one interrupted deployment → job |

The sensor detail carries `installations`, one entry per probe reporting the
sensor: `{"probe", "version", "current"}`. It replaced the bare
`probes: ["..."]` list - "outdated on twelve" is only useful together with
which twelve. Each deployment target records `previous_version`, so a rollout
answers "was v3, is now v4" per probe. A failed target carries `error_code`,
`error_params` and `error_details`. The corresponding entry in the job's
`result.failed` uses `probe`, `code`, `params` and `details`. Older records
may lack the parameters needed to interpolate a command name.

#### Recover an interrupted deployment

When a transaction may need recovery, the failed entry in the deployment
job's `result.failed` includes a `recovery` object with `sensor`, `username`
and `transaction`. A failed `probe.reconcile` job carries the same object in
`error_params.recovery` for a single probe or `result.failed[].params.recovery`
for a selection. Use the probe id for that NATS account and the sensor name
in the path. Send the exact transaction id in the body:

```json
{"transaction": "01JEXAMPLETRANSACTION"}
```

The action requires `sensor.deploy` and returns `202` with a `sensor.recover`
job. Its `result.outcome` is `already-committed`, `rolled-back` or `no-active`.
Only `already-committed` records the assignment, and only if the probe still
lists the sensor. A later removal leaves the assignment untouched and fails
the job with `probe.recovery_removed`. A different active transaction fails
the job with `probe.recovery_conflict` and stays untouched. If the probe
does not confirm the result after a second request, the job fails with
`probe.recovery_unknown`. Retry that job to check the same transaction again.

#### Test interfaces

A sensor that measures Wi-Fi needs a radio interface of its own. Reserving
one takes it away from NetworkManager permanently and cuts whatever it was
carrying, so the choice is made against what the probe reports rather than
against a name typed from memory.

| | |
| --- | --- |
| `GET /probes/{id}/wireless-interfaces` | the probe's radio interfaces, asked live |
| `POST /probes/{id}/sensors/{name}/interfaces/{interface}/reserve` | hand one to a sensor - returns a job |
| `POST /probes/{id}/sensors/{name}/interfaces/{interface}/release` | give it back to normal management - returns a job |

The listing states facts and passes no judgement: `reserved_by` names the
sensor that already holds an interface, `carries_default_route` says whether
taking it would cut the probe off, `connection` names what it is on right
now. Refusing belongs to the probe, which rejects an interface that is not
wireless, does not exist, or carries the host's only default route - that
refusal arrives here as a failed job with its reason.

Reading needs `sensor.read`, reserving and releasing need `sensor.configure`.
Both require helper version 5; an older probe answers that it does not know
the request, and the reservation stays a shell command there.

#### Configurations a sensor's helper holds

`wlan-auth` plans its measurements in a helper of its own on the probe, and
every configuration a sensor in PRTG asks for is a job there. A changed
parameter makes a new one; the old one pauses after three intervals
unasked and expires after an hour.

| | |
| --- | --- |
| `GET /probes/{id}/sensors/{name}/jobs` | the configurations the helper holds, asked live |
| `DELETE /probes/{id}/sensors/{name}/jobs/{label}` | remove one at once; `204`, audited as `sensor.forget_job` |

An entry names the job by `label` - the configuration without its
credentials, the value a sensor log record carries as `job` - with
`interface`, `ssid`, `stage`, the last `result` and `code` and their `age`,
`asked_every` and `asked_ago` in seconds, `idle` for a paused one,
`expires_in`, and the `sensor_id` from `--sensor-id` where the sensor sets
it. `auth` (`psk`, `peap` or `eap-tls`), `profile` - the variant the sensor
names with `--profile` - and `bssid` tell two configurations of one SSID
apart; a probe helper below version 18 leaves all three `null`. Credentials
never leave the probe, and neither does any hash over them. Reading needs
`sensor.read`, removing needs `sensor.configure`; both require helper
version 17.

#### Variants

A variant is the settings, credentials and files a sensor needs for one
purpose - one SSID, one site. It is stored as a profile under
`runtime/sensor-profiles/` and deployed to the probes it is assigned to.

| | |
| --- | --- |
| `GET /sensors/{name}/profiles` | the variants, with their probes and files |
| `GET /sensors/{name}/profiles/{profile}` | settings and the **names** of the stored credentials |
| `PUT /sensors/{name}/profiles/{profile}` | store one and deploy it - returns a job |
| `PUT /sensors/{name}/profiles/{profile}/files/{key}` | upload a certificate or key, base64 in `content_base64` |
| `DELETE /sensors/{name}/profiles/{profile}` | remove it here and from every probe - returns a job |

Writing needs `sensor.configure`; reading needs `sensor.read`. A sensor that
declares no settings, credentials or files answers `422` on all of these -
`aruba-uplink` takes its host and credentials from PRTG placeholders instead.

**A credential is never returned.** `GET` answers with the settings, plus
`secrets_set` naming which credentials are stored. An empty credential in a
`PUT` therefore means "leave it as it is", not "clear it" - otherwise every
edit of a variant would wipe its password.

**The values never reach the job.** The `PUT` writes them to the runtime
directory synchronously and the job it creates carries only the sensor, the
variant name and the probes; the handler reads the values back itself. Nothing
about a credential is written to SQLite, the job log or the audit trail - the
audit entry records the field names.

Uploaded files are described but never handed back, not even a public
certificate: the response carries name, size, fingerprint and the path the
file has on the probe. That path is what the platform writes into the profile,
and what the sensor script reads to find the file.

### Jobs

| | |
| --- | --- |
| `GET /jobs` | filter by `status`, `type`, `target_id` |
| `GET /jobs/{id}` | detail with steps and result |
| `GET /jobs/{id}/log` | the stored log |
| `GET /jobs/{id}/events` | server-sent events, `?after=<sequence>` |
| `POST /jobs/{id}/retry` | a new job with the same inputs |
| `POST /jobs/{id}/cancel` | ask it to stop |

Cancellation needs `job.cancel`. If the job is still queued, the response
shows `cancelled` and no worker can claim it. If a worker claimed it first,
the response shows `running` and the worker checks the request before starting
work and between targets. A detached job stays `detached` until its owner
reports the outcome. A finished job returns `409` with its final status, and
an unknown job returns `404`. Of two requests for the same queued job, one
cancels it and the other gets `409`; the stream announces the cancellation
once, after the request has committed.

A retry needs `job.retry` and, on top of it, what starting that kind of job
needs - an operator cannot repeat a certificate renewal an administrator ran,
and a rollout retry also needs `deployment.create`. The job detail lists those
permissions as `retry_permissions`. It is `null`, and a retry answers `409`,
for a stack update or a stack setup - their routes check more than a
permission, which a retry would skip - and for a type this release no longer
knows.

Retrying a failed or partial `sensor.deploy` is the one exception to "same
inputs": the retry gets a deployment row of its own and targets only the
probes that failed. Re-running into the original row would overwrite the
finished half of the history while its link kept pointing at the first job.
A cancelled rollout marks the probes it never reached as `cancelled` instead
of leaving them queued forever.

### Sensor logs

What probes report over their return channel, one record per finished sensor
run ([ADR 0013](../architecture/decisions/0013-probes-report-back-over-a-channel-of-their-own.md)).
Every route needs `sensor_log.read`, which every role holds; hiding a
timeline row needs `sensor.configure`.

| | |
| --- | --- |
| `GET /sensor-logs` | records, newest first, without their body |
| `GET /sensor-logs/streams` | one probe's runs per sensor and network, runs in a row folded into segments |
| `GET /sensor-logs/timeline` | one probe's runs per sensor and network, sliced into buckets of equal size |
| `GET /sensor-logs/timeline/run` | the run a click on one bucket of a timeline row opens |
| `POST /sensor-logs/hidden-streams` | take a timeline row off the page until its next run |
| `GET /sensor-logs/{id}` | one record with its body - the raw output of that run |
| `GET /sensor-logs/{id}/neighbours` | the previous and next run of the same stream |
| `GET /sensor-logs/events` | server-sent events, one `sensor_log.record` per newly stored record |

`GET /sensor-logs` takes these filters, all optional and combined with AND:

| Parameter | Matches |
| --- | --- |
| `probe` | the probe's NATS account |
| `sensor` | the sensor name, e.g. `wlan-auth` |
| `job` | exact measurement job label from the list, up to 64 characters; combine with `probe` and `sensor` |
| `ssid` | the network the run was about, from the body |
| `variant` | the variant the run was measured with - `profile` in the body |
| `result` | `ok`, `error` or `gap` |
| `since`, `until` | ISO 8601 times; without `since` the last 24 hours |
| `q` | case-insensitive text in the summary, the error code and the values in the body, as the sensor wrote them (quotes and backslashes included, field names not) |
| `limit`, `offset` | paging, `limit` up to 500, default 100 |

The answer is `{"items": [...], "total": n, "limit": n, "offset": n}`.
`total` counts every match, not only the page. An item carries the envelope
of the record, and the `ssid` and the `variant` (`profile`) from its body;
`variant` is `null` for a run that named none:

```json
{
  "id": "0b6f3c1e-8f0a-4d7e-9a43-6a2f1c9e5d10",
  "probe": "mpp-probe-01",
  "sensor": "wlan-auth",
  "job": "a1b2c3d4e5f6",
  "time": "2026-11-08T09:15:00Z",
  "result": "error",
  "code": "eap_failure",
  "summary": "EAP authentication failed",
  "ssid": "Example-Corp",
  "variant": "corp-certauth"
}
```

`result` is `gap` for a record the probe wrote when its buffer was full and it
had to drop older records; its body names the time range and how many were
lost. The list, live events and detail include the readable `target` when
the sensor recorded one. The detail adds `body`, including the versioned
[measurements and diagnostics](../guides/deploy-sensors.md#measurement-body-version-1).
For example, take `job` from a failed run, list the same probe, sensor and
job with `result=ok`, then request each run by ID to compare channel values.
The four non-WLAN sensors have a timeline row per measurement job. Stepping
between runs stays in that row. WLAN rows still follow SSID and variant,
including records written before the common body format.

`GET /sensor-logs/streams?probe=` folds one probe's runs into segments. A sensor that
runs every minute writes over a thousand records a day; listed one by one they
buried the single failure in between. This folds consecutive records of one
sensor and network that ended with the same `result` and `code` into a
segment, newest segment first:

```json
[
  {
    "sensor": "wlan-auth",
    "ssid": "Example-Corp",
    "total": 85,
    "results": {"ok": 84, "error": 1},
    "segments": [
      {"result": "ok", "code": null, "count": 74, "first": {...}, "last": {...}},
      {"result": "error", "code": "dhcp-timeout", "count": 1, "first": {...}, "last": {...}}
    ],
    "more_segments": 0
  }
]
```

`first` and `last` are the oldest and the newest record of the segment, in the
shape of a list item. `since` and `until` work as on the list, `segments`
caps how many are returned per stream (default 8, up to 50), and
`more_segments` counts the older ones left out. The records themselves stay
at `GET /sensor-logs`.

`GET /sensor-logs/timeline?probe=` is what the interface draws its timelines
from: with `sensor=` for that sensor's page on the probe, without it for the
small bar per sensor on the probe page. It slices the runs into buckets of
`bucket` seconds (default 900, from 300 to 86400), one row per sensor,
network and variant; `sensor` in the answer is `null` when none was asked
for. Two configurations of one SSID - PEAP and an EAP-TLS variant, say - are
two rows with their own figures. Runs that named no variant, older records
among them, stay in the network's row with `variant` `null`:

```json
{
  "probe": "mpp-probe-01",
  "sensor": "wlan-auth",
  "start": "2026-11-08T09:15:00Z",
  "until": "2026-11-09T09:12:41Z",
  "bucket_seconds": 900,
  "retained_since": "2026-10-27T00:00:00Z",
  "streams": [
    {
      "sensor": "wlan-auth",
      "stream": "[\"Example-Corp\",\"corp-certauth\"]",
      "ssid": "Example-Corp",
      "variant": "corp-certauth",
      "ok": 1076,
      "error": 22,
      "success_rate": 0.98,
      "runs_per_hour": 52.3,
      "last_failure": {...},
      "last_job": "a1b2c3d4e5f6",
      "buckets": [
        {"start": "2026-11-08T09:15:00Z", "ok": 13, "error": 0, "state": "ok", "code": null}
      ]
    }
  ]
}
```

Buckets are aligned to multiples of their size, so `start` can lie before
`since`. A bucket's `state` is `none` without a run, `ok` when every run
passed, `outlier` when its only failures were single runs between passing
ones, and `failing` when a failure lasted more than one run - or is the
newest run, since nothing has cleared it yet. `code` is the most frequent
error code in the bucket. A stream is `ended`, with its `last_run`, when it
has had no run for three of its usual intervals while another network of
the same sensor went on - a configuration PRTG no longer asks for, not a
probe that went offline. A bucket without a run of its own that is still
within one and a half of the stream's usual intervals after the run before it
carries that run's state, so a sensor that runs every half hour does not leave
every other bucket empty; only a longer pause shows as `none`. `success_rate` counts passed runs over all runs and
is `null` without one; `runs_per_hour` is taken over the buckets the runs
cover, so a probe that was offline for part of the window does not read as
measuring less often. `last_failure` has the shape of a list item. Older than
`retained_since` the retention has removed the records, so an empty bucket
there says nothing about the probe. A window of more than 1000 buckets is cut
to the newest 1000.

`stream` is the row's key among the sensor's other rows: its network and
variant. Treat it as opaque and send it back as is to the routes below; it is
spelled as a JSON list today, which may change. `last_job` is the helper's
label of the configuration behind the newest run, the `label` of
[the configurations a sensor's helper holds](#configurations-a-sensors-helper-holds).
A row somebody hid is left out until a run newer than the moment it was hidden
arrives.

`GET /sensor-logs/timeline/run?probe=&sensor=&stream=&since=&until=` answers
with the run a click on one bucket opens, in the shape of a list item: the
first failure between `since` and `until`, otherwise the first run there, and
for a bucket without a run of its own the run before it, whose state the
bucket is drawn in. 404 when the stream has no run up to `until`.

`GET /sensor-logs/{id}/neighbours` answers with the runs of the same probe,
sensor and stream on either side of a record, over the whole retention:

```json
{"record": {...}, "previous": {...}, "next": null}
```

All three have the shape of a list item; `previous` or `next` is `null` at
the end of the history. With `failures_only=true` passed runs are skipped on
both sides, while the record itself may be one that passed. Gaps are not runs
and never a neighbour.

`POST /sensor-logs/hidden-streams` takes a row off the sensor's timeline:

```json
{"probe": "mpp-probe-01", "sensor": "wlan-auth", "stream": "[\"Example-Guest\",null]"}
```

The answer repeats the row with `hidden_at`. The row comes back by itself with
the first run newer than that; hiding it again moves the moment forward. The
records stay in the sensor log, and there is no list of hidden rows. The
action is audited as `sensor_log.hide_stream` on the probe. To stop the probe
measuring the configuration as well, remove it with
`DELETE /probes/{id}/sensors/{sensor}/jobs/{label}`.

The event stream sends only what arrives while it is open - a page loads the
list first and adds what the stream announces. `?probe=` and `?sensor=` narrow
it. Each event's data has the same shape as a list item.

Records are kept as JSON Lines in the runtime, see
[the configuration reference](configuration.md#sensor-logs).

### NATS accounts

| | |
| --- | --- |
| `GET /credentials` | the accounts, and what each one is used by |
| `POST /credentials` | create an account with a random password |
| `POST /credentials/{username}/rotate` | rotate server and probe together → job |
| `DELETE /credentials/{username}` | delete an account - refused while a probe is enrolled on it |
| `GET /credentials/{username}/reveal` | the cleartext password, audited |

Before rewriting the server configuration the API compares its users with
the credential files and bcrypt registry. It can recover a single matching
shell account with an empty registry. Ambiguous users, unsupported permissions
or inconsistent records block the change with `nats.registry_conflict` (409
for synchronous requests, the job error code for rotation). See
[taking over a shell installation](../guides/operations.md#taking-over-a-shell-installation).

### Infrastructure and audit

| | |
| --- | --- |
| `GET /certificates` | CA and server certificate |
| `POST /certificates/server/renew` | → job, restarts NATS |
| `GET /trusted-cas` | outside CAs on record and the probes each is assigned to |
| `POST /trusted-cas` | add the CAs of one file |
| `PATCH /trusted-cas/{sha256}` | assign it to new probes, or stop doing so |
| `DELETE /trusted-cas/{sha256}` | remove one that no probe is assigned |
| `GET /iperf-endpoints` | measurement endpoints and who holds credentials |
| `GET /iperf-endpoints/{name}` | one of them, same shape as a list entry |
| `GET /overlay` | the hub, its peers and the path each one is on |
| `POST /overlay/enable` | turn the overlay on and start the hub |
| `POST /overlay/disable` | stop it; every peer keeps its address |
| `POST /overlay/peers` | → job, put probes on the overlay |
| `POST /overlay/peers/mode` | → job, change when their NATS traffic takes the tunnel |
| `POST /overlay/peers/remove` | → job, take them off again |
| `POST /overlay/peers/refresh` | → job, ask which path they are on now |
| `GET /audit-events` | filter by actor, action, object, result, time |

`enable` and `disable` are synchronous rather than jobs: they are a settings
form, and the mistakes they can make - an endpoint that is the NATS address, a
subnet probes already hold addresses from - are worth refusing in front of the
person typing rather than in a job log. Both need `overlay.enable`, which only
the administrator role carries; they create and remove a container with
network-admin rights in this host's network namespace.

Every peer carries both a `mode` and a `last_state`, and they answer
different questions. The mode is what the probe was told: `off`, `auto` or
`on`. The state is what it last reported doing - `direct`, `tunnel`, `down`,
`no_handshake`, or `stale` for a tunnel whose last handshake is more than
three minutes old. A probe in `auto` reporting `tunnel` is working, and it
also means its ordinary route is down. `last_state_at` is when the probe last
reported that state, in UTC; every answer renews it, a changed state or not.
Both are `null` until the probe has been asked, and again right after a mode
change, until it has answered under the new mode.

The four actions all take `probe_ids`, a list, because moving a site onto the
tunnel is the realistic operation. `POST /overlay/peers/mode` additionally
takes `force`: a switch to `off` goes over the probe's ordinary address, and
without `force` it is refused when the probe does not answer there. While the
overlay is turned off, `auto` and `on` are refused with `overlay.disabled`
(409) before a job exists; `off` is always accepted.

Only endpoints with `managed: true` allow password rotation and removal of
the service. For an unmanaged endpoint, `takeover_required` distinguishes a
shell installation from an explicitly external endpoint.

`holders` says who holds the credentials, and what a sensor object in PRTG has
to say to use them. It is a list rather than the bare names it replaced because
the answer belongs to the pair, not to the endpoint:

```json
{"probe": "mpp-berlin", "endpoints_held": 1,
 "uses_default_alias": true, "parameter_line": ""}
```

`endpoints_held` counts the registered endpoints that probe holds in total. At
one it also carries the `default` profile alias, so the sensor reads address,
port and user out of it and `parameter_line` is empty - which is the answer,
not a missing one. From two on the alias is gone and the line names the
profile, `--profile berlin`. The selector comes from the sensor's own parameter
declaration, so a sensor calling it `--variant` is quoted with `--variant`.

#### Trusted CAs

CAs from outside this platform that the hosts of probes trust, such as the
root and intermediate CA of a company PKI. They have nothing to do with the
CA in `GET /certificates` and `install-ca`, which NATS and the probes use
between themselves.

`GET /trusted-cas` needs `certificate.read`. Each entry has `sha256` (of the
DER certificate), `subject`, `issuer`, `not_before`, `not_after`, `status`
(`valid`, `expiring_soon` or `expired`), `probes`, the NATS accounts of the
probes it is assigned to, and `for_new_probes`.

`PATCH /trusted-cas/{sha256}` takes `{"for_new_probes": true}`. From then on
every newly enrolled probe is assigned the CA, and the enrollment job installs
it. If that fails, the enrollment still succeeds with a warning and the CA
shows up as a deviation. Probes that are enrolled already, or enrolled again,
keep their assignment.

`POST`, `PATCH` and `DELETE` need `certificate.trust`. The upload takes `{"content_base64": "..."}`: PEM with
one or more certificates, or a single DER certificate. It answers `201` with
the fingerprints as `added` and `known`. The file is accepted or refused as a
whole, and nothing of a refused file is stored:

| Code | HTTP | Reason |
| --- | --- | --- |
| `trusted_ca.invalid_file` | 422 | not X.509, or something else beside the certificates |
| `trusted_ca.private_key` | 422 | the file holds a private key |
| `trusted_ca.not_an_authority` | 422 | a certificate without `CA:TRUE` |
| `trusted_ca.expired` | 422 | a certificate that has expired |
| `trusted_ca.limit_reached` | 409 | more than 32 CAs on record |
| `trusted_ca.in_use` | 409 | on removal: still assigned to probes |

`POST /probes/actions/trusted-cas` needs `probe.update` and takes
`{"probe_ids": [...], "assign": [...], "unassign": [...]}` with fingerprints.
The assignment is stored with the request; the job then brings each host to
its whole assigned set. A probe that did not answer keeps its assignment and
shows the difference as a deviation once it answers again: repeat the action,
with both lists empty if nothing else changes. A CA that expired after it was assigned is left
out with a warning in the job log. The job renews the probe helper first where
it is older than version 33, the first one that knows the command.

`GET /probes/{id}` lists `trusted_cas` with `sha256`, `subject`, `not_after`
and `state`: `installed`, `missing`, `expired` (assigned, but no longer
rolled out), `unexpected` (rolled out by the platform earlier and not assigned
now) or `unknown` while no helper of version 33 has reported. `subject` and
`not_after` are `null` for a CA that is no longer on record. Certificates that
somebody placed on the host by hand are not listed. `missing` and `unexpected`
also raise the deviation `trusted_cas_differ`, which the reconciliation plan
fixes.

### Web accounts

`GET`/`POST /users`, `PATCH`/`DELETE /users/{id}`. The first administrator is
created through `POST /auth/setup` instead, which is refused once one exists.
It needs `setup_code`, the one-time code `prtg-nats setup` or
`prtg-nats setup-code` prints on the host; a missing or wrong code answers
`422` or `403 auth.setup_code_invalid` and creates nothing.
Which role may call what is in [Roles and permissions](../web/roles.md).

### Return channel

The routes a probe calls, under `/probe/v1` instead of `/api/v1`. They answer
only on the probe channel port (`PROBE_CHANNEL_PORT`, default `8443`). The web
port answers `/probe/*` with `404`, and the probe channel port answers
everything outside `/probe/v1` with `404`.

How the identity is established: the reverse proxy completes the TLS handshake
only with a client certificate signed by the probe CA, which issues it with
the subject `CN=<NATS username>`. It drops any `X-Probe-Identity` the client
sent and sets it to the verified certificate's subject, exactly as Go prints
it - `X-Probe-Identity: CN=mpp-berlin-01`. The backend takes the identity from
that header and from nothing else; a value that is not a single `CN=`
attribute is refused. No session and no permission apply: the identity is
checked against the probe inventory on every request, and one the inventory
does not hold is refused with `403` and `auth.probe_not_enrolled` - a retired
probe keeps a valid certificate until it expires.

| | |
| --- | --- |
| `POST /probe/v1/records` | hand over a batch of sensor log records |
| `POST /probe/v1/certificate` | renew the probe's client certificate |

```http
POST /probe/v1/records
Content-Type: application/json

{
  "records": [
    {
      "id": "0b6f3c1e-8f0a-4d7e-9a43-6a2f1c9e5d10",
      "sensor": "wlan-auth",
      "job": "a1b2c3d4e5f6",
      "time": "2026-11-08T09:15:00Z",
      "result": "error",
      "code": "auth-failed-eap",
      "summary": "EAP authentication failed",
      "body": {"ssid": "Example-Corp", "supplicant": ["…"]}
    }
  ],
  "buffer": {"bytes": 18432, "limit": 20971520}
}
```

```json
{"stored": ["0b6f3c1e-8f0a-4d7e-9a43-6a2f1c9e5d10"], "duplicates": []}
```

The record ID is a UUID set on the probe. Sending a batch again stores nothing
twice: records already stored come back under `duplicates`, and the probe drops
both lists from its buffer. A batch holds at most 500 records, and the proxy
refuses a request body over 16 MB. A `probe` field in a record is ignored -
who sent it is what the certificate says.

A record is not refused for its time. One more than an hour ahead of the
platform host, or outside what can be expressed in UTC, is stored under the
time it arrived: refusing it would cost the whole batch, and a day file far in
the future would outlast the retention.

A batch with no records is the channel's heartbeat: the service sends one
with its buffer figures at least every five minutes when there is nothing
else to deliver, and right after it starts. It is answered like any other
batch, with two empty lists, and moves the probe's last contact.

```http
POST /probe/v1/certificate
Content-Type: application/json

{"csr": "-----BEGIN CERTIFICATE REQUEST-----\n…\n-----END CERTIFICATE REQUEST-----\n"}
```

```json
{
  "certificate": "-----BEGIN CERTIFICATE-----\n…\n-----END CERTIFICATE-----\n",
  "not_after": "2027-02-06T09:15:00Z"
}
```

The probe renews over the channel its current certificate still opens. The
CSR is a PEM, EC or RSA, signed with the new key; it proves possession of
that key and contributes nothing else. The certificate is issued for the
calling probe, valid for 90 days, whatever subject the CSR names. An
unreadable CSR or one whose signature does not verify is refused with `422`
and `common.validation_failed`. Once a certificate has expired the probe can
no longer reach this route; a new one then comes through the management
channel, the way enrolment issued the first.

### Removed endpoints

**Breaking, deliberately:** `GET /auth/me` (a strict subset of
`GET /auth/state`), `GET /probes/{id}/deviations` (the detail carries the
same list), `GET /sensors/{name}/parameter-schema` (the sensor detail
carries the schema), the per-probe action twins (`/probes/{id}/validate`
and friends - the `/probes/actions/*` routes with a one-id selection do the
same), and the `stack_update` field of `GET /system/capabilities` (it cost
Docker calls on every page load; `GET /system/update` answers the question
when asked). Each had no caller in the interface or the tooling.

## Errors

One envelope, always:

```json
{
  "error": {
    "code": "probe.unreachable",
    "message_key": "errors.probe.unreachable",
    "params": { "probe": "mpp-probe-01" },
    "fields": [],
    "details": "ssh: connect to host … port 22: Connection timed out",
    "correlation_id": "01JC…",
    "retryable": true
  }
}
```

The server never returns a translated sentence. `message_key` and `params` are
resolved by the client; `details` is technical output and is never translated.
See [Languages and translation](../web/i18n.md).

For probe helper requests, the platform tries the next address only if it
cannot establish the SSH connection. If no address works, it reports
`probe.unreachable`. Once connected, a timeout or a lost session leaves the
outcome unknown. The platform reports `probe.command_interrupted` (HTTP 502,
`retryable: false`) and does not send the command over another route. Check
the probe's state before repeating the command.

`correlation_id` is echoed in the `X-Correlation-ID` response header and
appears in the server logs, in the job the request started and in the audit
record - one identifier follows an action all the way down.

## Status codes

| | |
| --- | --- |
| `200` / `201` / `204` | done |
| `202` | accepted, a job is running |
| `401` | not signed in |
| `403` | signed in, permission missing - the response names which |
| `404` | not found |
| `409` | conflicts with the current state, including a busy resource |
| `422` | validation failed, with the offending fields named |
| `502` / `504` | a probe or the NATS server did not answer |

## Observability

`GET /health` is liveness and touches no dependency. `GET /ready` reports each
dependency separately, so a missing Docker socket is visible as what it is -
reduced capability, not a failure.
