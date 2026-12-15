#!/usr/bin/env bash
#
# What the updater does inside its container. Two jobs, and the split matters:
#
#   probe   Says where the checkout stands and what the branch has. Safe to
#           run on a timer: it never moves the branch, the working tree or
#           the remote-tracking refs, and writes only a private ref.
#   apply   the update itself, one phase per invocation so the caller keeps
#           the job log truthful about where it stopped.
#
# The phases of `apply` are separate commands rather than one script because
# exactly one of them is the point of no return. Everything up to `build` can
# be undone by putting the checkout back; `recreate` replaces the container
# this platform runs in, and after it there is no process left to undo
# anything. Splitting them is what lets the caller offer a rollback for the
# common failure - a build that does not compile - and refuse to pretend it
# can offer one afterwards.

set -Eeuo pipefail

CHECKOUT="${PRTG_NATS_CHECKOUT:-}"
RUNTIME_DIR="${PRTG_NATS_RUNTIME_DIR:-/srv/prtg-nats/runtime}"
DEPLOY_KEY="${RUNTIME_DIR}/private/ssh/git-deploy"
KNOWN_HOSTS="${RUNTIME_DIR}/private/ssh/git_known_hosts"

die() {
  printf 'updater: %s\n' "$1" >&2
  exit "${2:-1}"
}

# The checkout is mounted at the same path it has on the host, which is not a
# detail: compose resolves a relative bind like ./web/Caddyfile against the
# project directory and hands the daemon an absolute path it reads as a host
# path. Mounted anywhere else, the recreated proxy would bind a directory that
# does not exist on the host and come up without its configuration.
require_checkout() {
  [[ -n "${CHECKOUT}" ]] || die 'PRTG_NATS_CHECKOUT is not set'
  [[ -d "${CHECKOUT}" ]] || die "checkout ${CHECKOUT} is not a directory"
  # A worktree keeps .git as a file pointing elsewhere, and that elsewhere is
  # not mounted here. Better to say so than to fail three commands later with
  # "not a git repository".
  [[ -e "${CHECKOUT}/.git" ]] || die "${CHECKOUT} is not a git checkout"
  [[ -d "${CHECKOUT}/.git" ]] ||
    die "${CHECKOUT}/.git is a file, so this is a git worktree; the updater needs the real repository"
  cd "${CHECKOUT}"
}

# Reaching the repository. The key is optional - a public repository over
# https needs none - but when it is there it is used exactly as strictly as
# the probe channel is: only this key, and only a host key we already know.
git_ssh_env() {
  [[ -f "${DEPLOY_KEY}" ]] || return 0
  local command="ssh -i ${DEPLOY_KEY} -o IdentitiesOnly=yes"
  if [[ -f "${KNOWN_HOSTS}" ]]; then
    command="${command} -o StrictHostKeyChecking=yes -o UserKnownHostsFile=${KNOWN_HOSTS}"
  else
    # Refusing outright would leave an installation unable to update because
    # of a file it was never told to create. Saying so on every fetch is the
    # compromise: it works, and it is on the record that it is unpinned.
    printf 'updater: no pinned host key at %s; the connection is unauthenticated\n' \
      "${KNOWN_HOSTS}" >&2
    command="${command} -o StrictHostKeyChecking=accept-new"
  fi
  export GIT_SSH_COMMAND="${command}"
}

# Which phase the updater has reached, for the job's step list.
#
# An explicit marker rather than leaving the caller to recognise "Building the
# images..." in the output: that would make a progress display depend on the
# wording of a status line, and the first time somebody improved that wording
# the steps would silently stop advancing.
phase_marker() {
  printf '::phase %s\n' "$1"
}

json_string() {
  # Enough escaping for what git hands us: quotes and backslashes in a commit
  # subject, and every control character flattened to a space.
  #
  # Flattened rather than dropped, and all of them rather than most: a failing
  # git command answers in several lines, and a raw newline inside a JSON
  # string is not an escape problem, it is an unparseable document. The caller
  # would then see "the updater produced nonsense" instead of the reason the
  # repository could not be reached.
  printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' | tr '\000-\037' ' '
}

# --- probe -----------------------------------------------------------------

# Which branch a channel moves. Stable takes the release tags, which sit on
# main; preview takes the test version tags, which sit on dev; development
# takes dev as it is. Because main is merged back into dev after every
# release, each target is a fast-forward of its branch - the checkout never
# has to leave a branch for a detached tag.
channel_branch() {
  case "$1" in
  stable) printf 'main' ;;
  preview | development) printf 'dev' ;;
  *) return 1 ;;
  esac
}

# The channel of an installation that never chose one: the one that keeps it
# where it already is. A checkout on main has only ever seen releases, and
# anything else has been following a development branch.
default_channel() {
  if [[ "$1" == "main" ]]; then
    printf 'stable'
  else
    printf 'development'
  fi
}

# The newest tag a channel offers, as "<tag> <commit>", from the output of
# `git ls-remote --tags` on stdin. Empty when the channel has none yet.
#
# Sorted by a key built here rather than with `sort -V`. The base image's sort
# is busybox, and GNU's -V would get the one comparison that matters wrong
# anyway: it puts 0.2.0 before 0.2.0-dev.2, where a release comes after every
# test version of itself.
newest_tag() {
  local channel="$1"
  local pattern='^v([0-9]+)\.([0-9]+)\.([0-9]+)(-dev\.([0-9]+))?$'
  local sha ref tag
  local -A commit_of=()
  while read -r sha ref; do
    [[ -n "${ref}" ]] || continue
    tag="${ref#refs/tags/}"
    # An annotated tag is listed twice: the tag object, and its commit under
    # ^{}. Only the commit can be compared with the checkout, so it wins.
    if [[ "${tag}" == *'^{}' ]]; then
      commit_of["${tag%'^{}'}"]="${sha}"
    elif [[ -z "${commit_of[${tag}]:-}" ]]; then
      commit_of["${tag}"]="${sha}"
    fi
  done

  local dev
  for tag in "${!commit_of[@]}"; do
    [[ "${tag}" =~ ${pattern} ]] || continue
    # Stable takes releases only. Preview takes test versions and releases, so
    # an installation testing 0.2.0-dev.3 still moves on to 0.2.0.
    if [[ -n "${BASH_REMATCH[4]}" ]]; then
      [[ "${channel}" == "preview" ]] || continue
      dev="0$(printf '%06d' "$((10#${BASH_REMATCH[5]}))")"
    else
      dev="1000000"
    fi
    printf '%06d%06d%06d%s %s %s\n' "$((10#${BASH_REMATCH[1]}))" \
      "$((10#${BASH_REMATCH[2]}))" "$((10#${BASH_REMATCH[3]}))" "${dev}" \
      "${tag}" "${commit_of[${tag}]}"
  done | sort | tail -n 1 | cut -d' ' -f2-
}

# Everything the interface needs to say "you are here, the channel is there",
# as one JSON object on stdout. Diagnostics go to stderr so the caller can
# parse stdout without filtering it.
cmd_probe() {
  require_checkout
  git_ssh_env

  local current head dirty
  current="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || printf 'HEAD')"
  head="$(git rev-parse HEAD)"
  dirty=false
  [[ -z "$(git status --porcelain)" ]] || dirty=true

  local channel="${1:-}" branch
  [[ -n "${channel}" ]] || channel="$(default_channel "${current}")"
  branch="$(channel_branch "${channel}")" || die "unknown channel: ${channel}"

  # ls-remote first: it answers whether there is anything new at all, and a
  # failure here is unambiguous about the repository being out of reach.
  #
  # A repository that cannot be reached is reported as exactly that. Folding
  # it into "nothing new" would be the worst possible lie here: an
  # installation whose deploy key expired would sit on an old version and
  # report itself up to date for as long as nobody looked.
  local remote_head="" version="" remote_error="" listing newest source=""
  if [[ "${channel}" == "development" ]]; then
    source="refs/heads/${branch}"
    if ! listing="$(git ls-remote origin "${source}" 2>&1)"; then
      remote_error="${listing}"
    else
      remote_head="$(printf '%s' "${listing}" | cut -f1)"
      [[ -n "${remote_head}" ]] ||
        remote_error="the branch ${branch} does not exist on origin"
    fi
  else
    if ! listing="$(git ls-remote --tags origin 'refs/tags/v*' 2>&1)"; then
      remote_error="${listing}"
    else
      # No tag on the channel yet is not an error: the repository answered,
      # it simply has nothing to offer here.
      newest="$(printf '%s\n' "${listing}" | newest_tag "${channel}")"
      if [[ -n "${newest}" ]]; then
        version="${newest%% *}"
        remote_head="${newest#* }"
        source="refs/tags/${version}"
      fi
    fi
  fi
  [[ -z "${remote_error}" ]] ||
    printf 'updater: could not reach the repository: %s\n' "${remote_error}" >&2

  # The release notes, the commit list and the question whether the channel
  # is ahead at all need the remote commit itself, and ls-remote only reported
  # its name. So it is fetched - into a ref of its own, never into the branch,
  # the remote-tracking refs, FETCH_HEAD or the working tree. An interrupted
  # fetch leaves at most objects nothing points to, which is not a state the
  # update can trip over: it fetches for itself and moves the checkout by
  # hash.
  #
  # Only when the commit is missing, so a timer that finds nothing new costs
  # one ls-remote as before. And never fatal: an installation that can list
  # the channel but not fetch it still gets told an update exists, just
  # without the notes.
  if [[ -n "${remote_head}" ]] && ! git cat-file -e "${remote_head}^{commit}" 2>/dev/null; then
    git fetch --quiet --no-tags --no-write-fetch-head origin \
      "+${source}:refs/prtg-nats/probe" >&2 ||
      printf 'updater: could not fetch %s for its release notes\n' "${source}" >&2
  fi

  # Where the channel stands relative to the checkout. Only "newer" is an
  # update: switching from development to stable usually points at a release
  # older than what is installed, and offering it would be a downgrade whose
  # database migrations cannot run backwards. "unknown" is a commit the fetch
  # above could not bring in; the checkout phase decides once it is here.
  local relation="" ahead=0 behind=0 commits='[]' changelog=''
  if [[ -n "${remote_head}" && "${remote_head}" == "${head}" ]]; then
    relation="same"
  elif [[ -n "${remote_head}" ]] && git cat-file -e "${remote_head}^{commit}" 2>/dev/null; then
    behind="$(git rev-list --count "HEAD..${remote_head}" 2>/dev/null || printf '0')"
    ahead="$(git rev-list --count "${remote_head}..HEAD" 2>/dev/null || printf '0')"
    if git merge-base --is-ancestor HEAD "${remote_head}" 2>/dev/null; then
      relation="newer"
      commits="$(list_commits "HEAD..${remote_head}")"
      changelog="$(changelog_of "${remote_head}")"
    else
      relation="behind"
    fi
  elif [[ -n "${remote_head}" ]]; then
    relation="unknown"
  fi

  printf '{"channel":"%s","branch":"%s","version":"%s","head":"%s",' \
    "${channel}" "$(json_string "${branch}")" "$(json_string "${version}")" \
    "$(json_string "${head}")"
  printf '"dirty":%s,"remote_head":"%s","relation":"%s",' \
    "${dirty}" "$(json_string "${remote_head}")" "${relation}"
  printf '"behind":%s,"ahead":%s,"reachable":%s,"error":"%s","commits":%s,' \
    "${behind}" "${ahead}" \
    "$([[ -z "${remote_error}" ]] && printf 'true' || printf 'false')" \
    "$(json_string "${remote_error}")" \
    "${commits}"
  printf '"checkout_version":"%s","changelog":"%s"}\n' \
    "$(json_string "$(changelog_version HEAD)")" "${changelog}"
}

# CHANGELOG.md as the given commit has it, base64 on one line. Encoded rather
# than escaped: json_string flattens newlines, and Markdown without its line
# breaks is no longer Markdown. Cut to the newest part - the notes only ever
# need the sections above the installed version, and the whole history would
# grow the probe's output with every release.
changelog_of() {
  local text
  text="$(git show "$1:CHANGELOG.md" 2>/dev/null)" || return 0
  printf '%s' "${text:0:65536}" | base64 | tr -d '\n'
}

# The newest version CHANGELOG.md names at the given commit. What the checkout
# holds stands in for the running version when the image carries no stamp.
changelog_version() {
  local text
  text="$(git show "$1:CHANGELOG.md" 2>/dev/null)" || return 0
  awk '/^## /{print $2; exit}' <<<"${text}"
}

# The commits between here and there, newest first, for the interface to list.
# Capped: a checkout left alone for a year should not answer with a thousand
# entries nobody reads.
list_commits() {
  local range="$1"
  local first=1
  printf '['
  while IFS=$'\x1f' read -r sha subject when; do
    [[ -n "${sha}" ]] || continue
    [[ ${first} -eq 1 ]] || printf ','
    first=0
    printf '{"sha":"%s","subject":"%s","date":"%s"}' \
      "$(json_string "${sha}")" "$(json_string "${subject}")" \
      "$(json_string "${when}")"
  done < <(git log --max-count=50 --format=$'%H\x1f%s\x1f%cI' "${range}" 2>/dev/null)
  printf ']'
}

# --- apply -----------------------------------------------------------------

# Bring the remote state in without touching the working tree yet. Separate
# from the checkout so a network failure fails before anything has moved.
phase_fetch() {
  require_checkout || return 1
  git_ssh_env
  phase_marker fetch
  printf 'Fetching %s...\n' "${1:-origin}"
  git fetch --prune origin || return 1
  printf 'Fetched.\n'
}

# Move the checkout onto the target commit, on its branch.
#
# On its branch, and that is the point of doing this in two steps rather than
# one `checkout <commit>`. A checkout left on a detached HEAD reports its
# branch as "HEAD", and the next `git pull --ff-only` somebody types on the
# console fails for a reason that has nothing to do with what they are doing.
# The installation should look the same after an update from the interface as
# after one from the command line.
#
# --ff-only, never a merge commit: a checkout that has diverged from the
# branch holds work somebody did on this machine. Fast-forward or stop.
phase_checkout() {
  require_checkout || return 1
  local branch="$1"
  local target="$2"
  [[ -n "${branch}" ]] || die 'no branch given'
  [[ -n "${target}" ]] || die 'no target commit given'

  phase_marker checkout
  git cat-file -e "${target}^{commit}" 2>/dev/null ||
    die "commit ${target} is not in this repository"
  # The probe could not tell for a commit it had not fetched yet. Now it is
  # here, and a target that does not contain the checkout is a downgrade or a
  # diverged branch - both stop before anything moves.
  git merge-base --is-ancestor HEAD "${target}" ||
    die "${target} does not contain the checkout; the channel has not caught up with this installation"

  printf 'Moving %s from %s to %s...\n' "${branch}" \
    "$(git rev-parse --short HEAD)" "$(git rev-parse --short "${target}")"
  git checkout --quiet "${branch}" || return 1
  git merge --ff-only --quiet "${target}" || return 1
  printf 'Checkout is at %s.\n' "$(git rev-parse HEAD)"
}

# What the build stamps into the images, the same three values
# export_build_stamp in prtg-nats sets on the shell path. GIT_VERSION was
# missing here, so an installation updated from the interface showed a bare
# commit even when it stood exactly on a release tag.
#
# Every value may come out empty, never fail: these used to be prefix
# assignments, where a failing git did not stop the script, and a stamp is
# not worth aborting an update over - a checkout git refuses to read for
# another owner is enough to make it fail.
export_build_stamp() {
  GIT_COMMIT="$(git rev-parse HEAD 2>/dev/null || printf '')"
  GIT_REF="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || printf '')"
  GIT_VERSION="$(git describe --tags --dirty 2>/dev/null || printf '')"
  export GIT_COMMIT GIT_REF GIT_VERSION
}

# The long one, and the last one that can still be undone: nothing has been
# replaced while this runs. A build that fails leaves the running stack
# exactly as it was.
#
# The explicit `|| return 1` is not decoration. Bash suspends errexit inside a
# condition, and this function is called from one - without it a failing build
# would fall through to the line below, report success, and the rollback that
# exists for exactly this case would never run.
phase_build() {
  require_checkout || return 1
  phase_marker build
  printf 'Building the images...\n'
  export_build_stamp
  docker compose --project-directory "${CHECKOUT}" build --pull || return 1
  printf 'Build finished.\n'
}

# The point of no return. This replaces prtg-nats-web-api, so the process that
# asked for the update stops existing partway through this command.
#
# No --force-recreate, deliberately, and unlike the shell path: compose then
# recreates only what actually changed. The proxy runs a pinned image with an
# unchanged configuration and stays up, which is what lets the browser show a
# "coming back" page instead of a connection error.
phase_recreate() {
  require_checkout || return 1
  phase_marker recreate
  printf 'Recreating the stack...\n'
  export_build_stamp
  docker compose --project-directory "${CHECKOUT}" up -d --remove-orphans || return 1
  printf 'Stack recreated.\n'
  recreate_proxy_if_stale || return 1
}

# The one case where leaving the proxy up is wrong: its configuration changed.
#
# compose cannot see that. The Caddyfile is bound as a single file, and compose
# compares the bind's path, not its content, so the proxy counts as unchanged.
# The running proxy cannot see it either: git replaces the file on checkout
# rather than writing into it, and a single-file bind keeps pointing at the
# file that was there when the container started. A changed Caddyfile reached
# an installation only through `prtg-nats update`, which recreates everything.
#
# So compare what the proxy reads with the file bound into it, and recreate
# only the proxy when they differ. Content rather than commits, because that
# also catches a Caddyfile pulled by hand before a rebuild, and the proxy keeps
# serving through every update that leaves its configuration alone.
recreate_proxy_if_stale() {
  local proxy source running
  proxy="$(docker compose --project-directory "${CHECKOUT}" ps -q web-proxy 2>/dev/null)" ||
    return 0
  # Not running means up -d just created it, from the current file.
  [[ -n "${proxy}" ]] || return 0
  source="$(docker inspect "${proxy}" --format \
    '{{range .Mounts}}{{if eq .Destination "/etc/caddy/Caddyfile"}}{{.Source}}{{end}}{{end}}' \
    2>/dev/null)" || return 0
  [[ -n "${source}" && -f "${source}" ]] || return 0
  running="$(docker exec "${proxy}" cat /etc/caddy/Caddyfile 2>/dev/null)" || return 0
  [[ "${running}" != "$(cat "${source}")" ]] || return 0

  printf 'The proxy configuration changed; recreating the proxy...\n'
  docker compose --project-directory "${CHECKOUT}" up -d --no-deps --force-recreate \
    web-proxy || return 1
  printf 'Proxy recreated.\n'
}

# The whole sequence, for the caller that hands over and stops watching. The
# rollback is here rather than at the caller because after `recreate` there is
# no caller left to run one.
cmd_apply() {
  local branch="${1:-}"
  local target="${2:-}"
  local rollback_to="${3:-}"
  [[ -n "${branch}" ]] || die 'apply needs a branch'
  [[ -n "${target}" ]] || die 'apply needs a target commit'

  phase_fetch
  phase_checkout "${branch}" "${target}"

  if ! phase_build; then
    printf 'The build failed.\n' >&2
    if [[ -n "${rollback_to}" ]]; then
      printf 'Putting the checkout back to %s. Nothing was replaced.\n' \
        "${rollback_to}" >&2
      # reset rather than checkout: the branch itself was fast-forwarded a
      # moment ago, so putting only the working tree back would leave it
      # pointing at the version that does not build. Safe here for the same
      # reason the fast-forward was - the commits being left behind are on
      # the remote, and preflight has already refused a dirty checkout.
      git reset --hard --quiet "${rollback_to}" ||
        printf 'The checkout could not be put back.\n' >&2
    fi
    exit 2
  fi

  phase_recreate
  printf 'Update complete.\n'
}

# Build and replace, without touching the checkout.
#
# For the state where somebody pulled on the host and never rebuilt: the
# checkout is already where it should be, and fetching or moving it would be
# work with nothing to do. Which also means there is nothing to roll back if
# the build fails - the checkout was never moved, so the running stack is
# simply left alone.
cmd_rebuild() {
  if ! phase_build; then
    printf 'The build failed. Nothing was replaced.\n' >&2
    exit 2
  fi

  phase_recreate
  printf 'Rebuild complete.\n'
}

# --- dispatch --------------------------------------------------------------

case "${1:-}" in
probe)
  shift
  cmd_probe "$@"
  ;;
apply)
  shift
  cmd_apply "$@"
  ;;
rebuild)
  shift
  cmd_rebuild "$@"
  ;;
fetch)
  shift
  phase_fetch "$@"
  ;;
checkout)
  shift
  phase_checkout "$@"
  ;;
build)
  shift
  phase_build "$@"
  ;;
recreate)
  shift
  phase_recreate "$@"
  ;;
noop)
  # What compose runs when it builds this image. The build is the point.
  exit 0
  ;;
*)
  die "unknown command: ${1:-<none>}"
  ;;
esac
