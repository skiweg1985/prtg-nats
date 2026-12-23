---
title: Screenshot demo
role: developer
updated: 2026-12-23
---

# Screenshot demo

A local, fictional PRTG-NATS installation for the user guide's screenshots.
It runs the real backend from this checkout against fakes for everything it
would otherwise reach over the network, so every page looks like a healthy
installation in daily use. Nothing here runs in production or in an image.

## What is real and what is faked

Real: the backend, its database, the runtime it creates with its own setup
job, every job, deployment and audit entry (created through the API as the
account that would have done it), and a NATS server using the image pinned
in `compose.yaml`. The six probes connect to `prtg-nats-guide-demo-nats`
with their own credentials.

Faked, in `fakes.py`:

- the SSH channel to probes and iperf endpoints - answers in the helper
  protocol and keeps what each "host" holds in `STATE/fake-hosts.json`;
- the PRTG core API (`https://prtg.example.test:1616`), and the check of
  its probe adapter on port 23563, which answers as a core on 26.4 does;
- the Docker socket - `prtg-nats` maps to the demo container only, the proxy
  and the overlay hub exist as states, nothing else is touched;
- the updater container - a throwaway git checkout in `STATE/checkout`
  whose `dev` branch is four commits behind its origin;
- the two network checks of the stack verification, which go to the demo
  NATS on loopback instead of `nats.example.test`.

Two things are written to the database directly: the history is moved into
the past after seeding, and one audit entry with the result "denied" exists,
because no route writes one.

## Run it

Needs Docker, `lsof`, `uv` (or Python 3.11), and `npm` for the interface.
No root.

```bash
web/frontend/guide/demo/run.sh            # backend, NATS, seed (first run ~2 min)
web/frontend/guide/demo/frontend.sh       # Vite dev server against it
```

Both take an optional state directory (default `/tmp/prtg-nats-guide-demo`,
or `PRTG_NATS_DEMO_STATE`). The first free port from each default is used
and kept in `STATE/ports.json`:

| What | Default | URL |
| --- | --- | --- |
| Backend API | 18100 | <http://127.0.0.1:18100/api/docs> |
| NATS client port | 24561 | loopback only |
| NATS monitoring | 18222 | <http://127.0.0.1:18222/varz> |
| Interface (Vite) | 15173 | <http://127.0.0.1:15173> |

`frontend.sh` sets `VITE_API_PROXY_TARGET` to the backend's address, which
`vite.config.ts` uses for its `/api` proxy instead of port 8100.

Accounts (test values for this local instance only):

| Account | Name | Role | Password |
| --- | --- | --- | --- |
| `admin` | Alex Admin | administrator | `demo-admin-2026!` |
| `olga` | Olga Operator | operator | `demo-olga-2026!` |
| `viktor` | Viktor Viewer | viewer | `demo-viktor-2026!` |

Logs are in `STATE/backend.log` and `STATE/vite.log`.

## Demonstrate a restore

Stop a running demo first, keeping its state. Start it with:

```bash
PRTG_NATS_DEMO_RESTORE=1 web/frontend/guide/demo/run.sh
web/frontend/guide/demo/frontend.sh
```

This skips the deliberately stalled rollout: the API refuses to restore
while any job is active. As `admin`, open **Infrastructure → Maintenance**,
export the runtime and wait for the job to finish. Select that export under
**Restore the runtime**, preview it and confirm its name. Use only a demo
export: the demo replaces its actual runtime and database.

The Docker fake asks the demo server to shut down Uvicorn and replace its
own process. The real startup code applies the pending restore, including
the safety export and the restart of the demo NATS container. Vite stays
up. After the sign-in prompt returns, sign in again and check **Jobs**.
Stop the demo and run it without the variable to show the rollout again.

## Stop it

```bash
web/frontend/guide/demo/stop.sh           # keeps the state for the next run
web/frontend/guide/demo/stop.sh --purge   # also deletes the state directory
```

A restart without `--purge` keeps the seeded history. The rollout that is
shown as running is started again on every start; the one from the previous
run is ended by the job runner's recovery and stays in the list as cancelled.
The NATS container is recreated on each start, so its counters begin at
zero.

## The demo world

For the interactive topology alone, run `npm run demo:topology` from
`web/frontend` and open <http://localhost:5483/probes?view=topology>. This
preview runs the application against five read-only HTTP fixtures, without
Docker or a database. Hamburg has a sensor warning and a working core
connection. Append `&fleet=20`, `&fleet=50` or `&fleet=120` to inspect larger
fleets. Only the probe views have representative data in this preview.

`&scenario=outage` cycles Frankfurt's fixture between connected and
disconnected on a forty-second loop. Traffic counters in this read-only demo
are synthetic. `node guide/shots/topology-qa.mjs` drives this preview through
the checks of the view and measures its frame rate.

All values are from documentation ranges or `.test`; see `world.py`.

| Probe | PRTG status | What to look for |
| --- | --- | --- |
| `probe-berlin-01` | `connected` | linked by hand, managed over the overlay |
| `probe-hamburg-01` | `connected` | linked automatically by name during sync, two outdated sensors |
| `probe-leipzig-01` | `disconnected` | unreachable since yesterday |
| `probe-bremen-01` | `ambiguous` | two objects named `Bremen-Werk` to choose from |
| `probe-kiel-01` | `pending_approval` | renamed in PRTG, rollout in progress |
| `probe-nord-01` | `not_found` | no matching PRTG object |

The hosts of Berlin and Hamburg trust the two CAs of a fictional company PKI.
Roll them out to Nord and Leipzig together to see a job that succeeds in part:
Leipzig does not answer, and its page shows both CAs as unknown. A job for
Bremen or Kiel waits for the stalled rollout there. An older state directory
has no trusted CAs; start with a fresh one.

Berlin and Leipzig were marked as registered before the API was configured.
Clear the demo API token to see those fallback values. Use a fresh state
directory to get all six probes if you already have an older demo.

Files: `run.sh`, `frontend.sh`, `stop.sh` drive it; `server.py` starts the
backend with the fakes; `prepare.py` lays out the state directory; `seed.py`
writes the history; `world.py` holds the names and addresses.
