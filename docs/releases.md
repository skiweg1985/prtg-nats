---
title: Releases
role: maintainer
updated: 2026-12-31
---

# Releases

`main` holds the released state: a merge into `main` means this state is
released. `dev` collects the daily work, and every feature and fix pull
request targets it, as before. Which version runs on an installation is
decided by the branch it follows, see [Rolling out](#rolling-out).

While the project is a pilot, versions stay at `0.x`. The repository owner
decides on `1.0.0` when the platform is accepted for regular operation.

## Systems and approvals

[release.yml](../release.yml) holds the branches, version files, checks,
systems and approvals, and is authoritative for them. This page explains the
process and its special cases.

- `dev` stays open all the time; there are no `release/X.Y.Z` branches, and
  `release/test-*` are work branches of past test versions. Read the file
  from `origin/dev`, not from a checkout. A change to it counts once it is
  merged there, and the repository owner decides individually on every merge
  that changes approvals or systems.
- The one installation in use counts as the test system, `tst`. A production
  system is added to the file once there is one. This repository is public, so
  host names stay out of it: whoever prepares a rollout asks the repository
  owner for the host.
- `ask` means asking before that step, every time. A merge into `main`, a
  release and a rollout to production are asked individually in any case.

## Version numbers

All files under `version.files` in [release.yml](../release.yml) carry the same
number. `package-lock.json` has it twice, at the top and under
`packages[""]`; in `CHANGELOG.md` it is the first `##` heading.
`./tests/check-version.py` compares them and runs in CI with the static
checks. `grep -rn '<old version>'` finds a place the list forgot.

The interface does not read these files. The build stamps
`git describe --tags` into the image, and the *Updates* page shows it:
`v0.2.0` for a build exactly on the tag, `v0.2.0-3-gabc1234` three commits
past it. The tag is what makes a version visible on an installation.

What a change means for the people using it decides the step. Fixes and
small compatible improvements of an existing workflow are a patch (`0.2.0`
to `0.2.1`). A new compatible workflow - a new sensor, a new page, a new
command - is a minor release (`0.2.0` to `0.3.0`). With several changes, the
highest step counts. An incompatible change is explained in the changelog;
in the pilot it raises at least the second number, from `1.0.0` on the first.

## Test versions

A state of `dev` that goes onto a real installation for testing before the
release is a test version: `<next version>-dev.<N>`, for example
`0.2.0-dev.1`, counting up with every state that goes out.

1. Fetch first and count from the remote, never from an earlier checkout -
   several people and agents work on `dev` at the same time:

   ```bash
   git fetch origin --tags
   git tag -l 'v0.2.0-dev.*' --sort=-v:refname | head -1
   git show origin/dev:web/backend/pyproject.toml | grep '^version'
   ```

   `<N>` is the higher of the two numbers plus one.
2. A pull request into `dev` sets the number in every version file and adds
   a section at the top of `CHANGELOG.md` with what came in since the
   previous test version. The version change is a commit of its own. A
   conflict in a version file or the changelog means somebody else took the
   number: rebase onto `origin/dev`, count again, take the next one.
3. After the merge, the merge commit gets an annotated tag
   `v0.2.0-dev.<N>` and a GitHub release marked as a pre-release, see
   [Tag and release](#tag-and-release).

When a change raises the step while test versions are collected - a new
workflow after `0.2.1-dev.2`, say - the next test version is `0.3.0-dev.1`.
The old number gets no release; its tags stay.

## Releasing

1. Whoever looks after the release opens a pull request from `dev` into
   `main`. It sets the number without a suffix in every version file and
   merges the changelog sections of all test versions since the last release
   into one section `<version> - <kind> (<date>)`, including those with a
   number that was skipped.
2. The pull request names the person responsible for the release, what was
   tested and on which installation, and what was not tested. A database
   migration in the range needs its way back stated, see
   [When an update does not come back](guides/operations.md#when-an-update-does-not-come-back).
3. The responsible person reviews scope and test results, approves and
   merges with a merge commit - not squash, not rebase, so that `main` and
   `dev` keep one history. The ruleset blocks direct and force pushes to
   `main` and `dev`; the approval itself happens in the pull request.
   Releasing is that person's decision, not an agent's.
4. The merge commit on `main` gets the annotated tag `v<version>` and a
   GitHub release, see [Tag and release](#tag-and-release).
5. A pull request from `main` into `dev` brings the merge commit back. It
   changes no file; without it `git describe` on `dev` never sees the release
   tag, and the next release pull request starts from a diverged history.

A single urgent fix can branch from `main` and go straight into `main` as a
patch release. It is brought back into `dev` the same way.

## Tag and release

The tag goes on the exact merge commit, even when the branch has moved on
since, and it is pushed before the release is created. A published tag is
never moved or rewritten; a correction is a new version.

```bash
git fetch origin
M=$(git rev-parse origin/main)                       # or the dev merge commit
git log --oneline -1 "$M"                            # must be the merge
git show "${M}:web/backend/pyproject.toml" | grep '^version'
git ls-remote --tags origin "v0.2.0"                 # must be empty
git tag -a "v0.2.0" "$M" -m "prtg-nats 0.2.0 - minor release" &&
  git push origin "refs/tags/v0.2.0" &&
  gh release create v0.2.0 --verify-tag --prerelease \
    --title "prtg-nats 0.2.0" --notes-file notes.md
```

Write `"${M}:path"` with braces: in zsh `$M:w` is a modifier, not a path.
The notes are the changelog section of the version, plus migration steps,
known limits and the way back where they apply. A test version's notes say
it lies on `dev`. Pilot releases and test versions are pre-releases.

## Rolling out

Which version an installation takes is its update channel, chosen on the
*Updates* page:

- *Stable* moves to the newest release tag `vX.Y.Z` on `main`. For
  production installations.
- *Preview* moves to the newest tag, test versions `vX.Y.Z-dev.N` included.
  For test installations: they get exactly the test versions this page
  publishes, and the release after them.
- *Development* moves to the tip of `dev`, with everything merged between
  test versions. For development and the test system.

A tag only reaches an installation once it is pushed, so the tag is what
publishes a version - see [Tag and release](#tag-and-release). Each target is
a fast-forward of its branch because the release tag sits on `main` and
`main` is merged back into `dev`; a skipped back-merge leaves *Preview*
installations without the release. An installation that never chose a
channel keeps its branch: `main` becomes *Stable*, anything else
*Development*.

The dialog that starts an update shows the `CHANGELOG.md` sections the
offered version has above the installed one. The changelog section is
therefore what operators read before they update: write it for them, not
for the people who reviewed the pull requests. An installation whose
version the branch's changelog does not name - one that followed `dev` past
test versions a release has since merged - sees no notes.

To roll out, open *Updates* in the interface and start the update - the same
steps as under
[Updating the repository](guides/operations.md#updating-the-repository).
Before and after, compare what the page reports: the version shown must be
the tag, and the running image, the checkout and the offered version must
name the same commit. Then check the API log for errors and a probe for a
current reading.

### Rolling back

A rollback is the rollout of the previous tag from the command line, after
restoring the runtime archive the update took if the newer version migrated
the database:

```bash
cd /opt/prtg-nats
sudo git checkout --detach v0.1.0
sudo ./prtg-nats update
```

The release tag is not moved for it. Afterwards `git switch main` puts the
checkout back on the branch, so the next update from the interface works
again.
