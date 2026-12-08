#!/usr/bin/env bash
# ops/backup-exports.sh — nightly offsite push of exports/ to a private
# git remote. Run from root's cron (see docs/RUNBOOK.md "Cron setup").
#
# The remote itself is never named or defaulted here — see BACKUP_REMOTE
# below (#243). Which host/account/repo this actually points at is an
# operational value, not something this public repo should carry; it
# lives in the private ops doc and on the droplet only.
#
# The push credential is host-side only — a root-owned SSH deploy key
# (0600; its path is in the private ops doc), referenced via a
# ~/.ssh/config Host alias — and never enters a container. compose.yaml's `env_file: .env`
# is read by the `jobs` container; a credential placed in .env would be
# exposed to every job command run through it. This script and its key
# live entirely outside that boundary, on the host, run by root.
#
# `exports/` is treated as its own standalone git repo, nested inside the
# app repo's already-fully-gitignored exports/ directory — no submodule
# conflict, since the parent repo never walks into an ignored path.
# The market-data cache is NOT in exports/ (9b): it lives in its own bind
# mount, ./cache, because it holds the raw option-chain payload (~13 MB of
# vendor data) that must never ride this push. After a restore the app comes
# up UNAVAILABLE until the refresh job has run once (RUNBOOK §7 step 4, §11).
# What the nightly refresh does leave under exports/ is chain-history/, a
# small daily extract (about 5 MB a year) that this push does carry.
#
# exports/config-backup/ips.yaml is a copy of config/ips.yaml, staged by
# stage_policy_snapshot() below (#301) so it rides this same push, remote
# and credential — config/ips.yaml itself is baked into the image at
# build time (Dockerfile COPY), never bind-mounted, so it is otherwise
# unreachable from anywhere this cron or a container could back it up.
# This does NOT change what SECURITY.md's public-repo rule covers: this
# repo's tracked files are untouched, config/ips.yaml stays gitignored,
# and *.example.yaml stays the tracked template. See SECURITY.md's "Why
# the offsite backup carries policy but not secrets" for why pushing
# policy (not .env) to this private remote is a deliberate, bounded
# exception to that rule rather than a loosening of it.
#
# #320: the push is now `age`-encrypted, to TWO independent recipients
# (age -R, a recipients file of public keys — see BACKUP_AGE_RECIPIENTS_
# FILE below) — the key-escrow step the paragraph above used to call a
# prerequisite. Recipient 1 is the operator's own key; recipient 2 is a
# second key deliberately escrowed for the continuity scenario (kept
# somewhere reachable without the operator — see docs/continuity-annex.md)
# — either PRIVATE key alone decrypts a backup, so losing access to one
# does not lock the other out. Only the two PUBLIC keys ever touch this
# droplet, in BACKUP_AGE_RECIPIENTS_FILE; neither private key is generated,
# stored, or read here, and this script has no decrypt path at all — see
# docs/RUNBOOK.md §7 for the restore-side decrypt step. See SECURITY.md's
# "Why the offsite backup carries policy but not secrets" for what this
# does and does not change: `.env` still never rides this channel, encrypted
# or not — that boundary is architectural (host-only, never through a
# container's env_file), not a confidentiality trade this encryption makes.
#
# What actually gets pushed changed shape here too: rather than the raw
# files of exports/ tracked directly, a single encrypted archive
# (exports.tar.age, built fresh from exports/'s own current content
# every run) is the only thing exports/.git tracks — see
# stage_encrypted_snapshot() below for why (age's ciphertext is
# non-deterministic even for identical input, so diffing it directly
# would defeat the existing "nothing changed tonight" no-op detection).
# exports/.gitignore (written by this script, not hand-maintained)
# untracks everything else, so a stray `git add -A` can never
# accidentally commit a raw, unencrypted file here again.
#
#
# Exit 1 without archiving when the position history is damaged or could
# not be checked (9d.3, #445; see require_whole_history below).
#
# Exit 0, quietly, when there is nothing new to commit — that is the
# normal nightly state, not a "didn't run." Any git failure (init, add,
# commit, push) is fatal via `set -e` and must be treated as a backup
# outage, not silently retried.
#
# Pings BACKUP_HEARTBEAT_URL (healthchecks.io-compatible) on both success
# paths — a real push and a clean no-op alike — never on a failure. See
# ping_heartbeat() below and docs/RUNBOOK.md §13.
#
# Overridable for testing (and for a non-default host layout) via env:
#   DELTADEWA_REPO_DIR — the app repo checkout (default below)
#   DELTADEWA_BACKUP_ENV_FILE — path to the optional token-alternative
#                   file described below (default below)
#   BACKUP_HISTORY_CHECK — an executable to run instead of the history
#                   check below (for tests only; the default runs
#                   `history_cli check` in the jobs container)
#   BACKUP_AGE_RECIPIENTS_FILE — path to the age recipients file (default
#                   below). Its *content* (public keys, one per line —
#                   age's own -R/--recipients-file format) is not
#                   sensitive, unlike BACKUP_REMOTE/BACKUP_HEARTBEAT_URL
#                   below — so a default path is fine here, and it may be
#                   set via /etc/deltadewa/backup.env like they are, purely
#                   for consistency with how this script already reads
#                   host-side config, not because the value would be
#                   harmful in .env. It still isn't read from .env: this
#                   script never reads .env at all, for anything.
#
# Required, no default (#243 — a hardcoded remote here would be exactly
# the kind of leak #245 fixed for config/ips.yaml):
#   BACKUP_REMOTE — the full destination git remote URL (an ~/.ssh/config
#                   Host alias form like `<alias>:<repo>.git`, or a full
#                   https:// URL). Never read from .env (same host-only
#                   boundary as BACKUP_HEARTBEAT_URL — set it in root's
#                   crontab or /etc/deltadewa/backup.env, see RUNBOOK.md
#                   §10 — both are sourced/checked below before use).
#                   Reconciled against exports/.git's actual origin on
#                   every run, not just at first init — see the
#                   remote-reconcile block below. If BOTH the crontab
#                   environment and backup.env set this (or
#                   BACKUP_HEARTBEAT_URL), the environment wins (#253) —
#                   a plain `source` has no notion of "already set", it
#                   just assigns, so a bare `if [ -f ... ]; then source
#                   ...; fi` used to let the file silently clobber an
#                   operator's explicit `BACKUP_REMOTE=... ./backup-
#                   exports.sh`. See the pre-source capture below.
set -euo pipefail

REPO_DIR="${DELTADEWA_REPO_DIR:-/home/deploy/deltadewa}"
EXPORTS_DIR="${REPO_DIR}/exports"
BACKUP_ENV_FILE="${DELTADEWA_BACKUP_ENV_FILE:-/etc/deltadewa/backup.env}"
BACKUP_AGE_RECIPIENTS_FILE="${BACKUP_AGE_RECIPIENTS_FILE:-/etc/deltadewa/backup-age-recipients.txt}"

# Where a heartbeat-ping failure gets recorded so the weekly digest can
# surface it (#252 — see ping_heartbeat() below). exports/ is the only
# filesystem path both this root cron and the `deploy`-run `jobs`
# container share (compose.yaml bind-mounts only exports/, not the repo
# root), so that's where this has to live despite being cron metadata
# rather than portfolio data; deltadewa.reporting.weekly_report reads it.
BACKUP_HEARTBEAT_STATUS_FILE="${EXPORTS_DIR}/.backup-heartbeat-status.json"

# Optional token-based alternative to the SSH deploy key described above —
# root-owned 0600, NEVER .env (compose reads that and would expose it to
# containers). Sourced first, before BACKUP_REMOTE is required below, so
# a deploy that sets BACKUP_REMOTE (and/or BACKUP_HEARTBEAT_URL) only in
# this file rather than in root's crontab still works.
#
# Environment beats file (#253): capture whatever the environment already
# had *before* sourcing, then restore it afterwards if it was non-empty —
# `source` would otherwise let the file overwrite an explicitly-set
# `BACKUP_REMOTE=... ./backup-exports.sh` silently.
if [ -f "${BACKUP_ENV_FILE}" ]; then
    PRE_SOURCE_BACKUP_REMOTE="${BACKUP_REMOTE:-}"
    PRE_SOURCE_BACKUP_HEARTBEAT_URL="${BACKUP_HEARTBEAT_URL:-}"

    # shellcheck disable=SC1090
    source "${BACKUP_ENV_FILE}"

    if [ -n "${PRE_SOURCE_BACKUP_REMOTE}" ]; then
        BACKUP_REMOTE="${PRE_SOURCE_BACKUP_REMOTE}"
        echo "backup-exports: BACKUP_REMOTE from environment (overriding backup.env)"
    elif [ -n "${BACKUP_REMOTE:-}" ]; then
        echo "backup-exports: BACKUP_REMOTE from backup.env"
    fi

    if [ -n "${PRE_SOURCE_BACKUP_HEARTBEAT_URL}" ]; then
        BACKUP_HEARTBEAT_URL="${PRE_SOURCE_BACKUP_HEARTBEAT_URL}"
        echo "backup-exports: BACKUP_HEARTBEAT_URL from environment (overriding backup.env)"
    elif [ -n "${BACKUP_HEARTBEAT_URL:-}" ]; then
        echo "backup-exports: BACKUP_HEARTBEAT_URL from backup.env"
    fi
fi

: "${BACKUP_REMOTE:?BACKUP_REMOTE is not set — see docs/RUNBOOK.md §10 (or the private ops doc) for the offsite backup remote URL}"

# #320: fail loudly rather than push in the clear. A missing `age` binary
# or an empty/missing recipients file must never silently fall back to
# an unencrypted push — that would be the exact false-green failure this
# feature exists to remove, arriving via the one path that's easiest to
# miss (a cron nobody watches). Checked eagerly, before anything else
# below does real work.
if ! command -v age >/dev/null 2>&1; then
    echo "backup-exports: 'age' is not installed — see docs/RUNBOOK.md §1 for the install step" >&2
    exit 1
fi
if [ ! -s "${BACKUP_AGE_RECIPIENTS_FILE}" ]; then
    echo "backup-exports: ${BACKUP_AGE_RECIPIENTS_FILE} is missing or empty — see docs/RUNBOOK.md §10 for setting up the two escrowed age recipients before backups can run" >&2
    exit 1
fi

# Dead-man's-switch ping (healthchecks.io-compatible), the bash-side
# equivalent of deltadewa/heartbeat.py's ping() — this cron runs on the
# host, outside any Python venv, so it can't reuse that module directly,
# but the contract is the same: never fail the job it's reporting on. A
# ping failure (curl exit, or a non-2xx like 400) stays exit-0 here too —
# flipping that would mean an unrelated monitoring hiccup starts reading
# as a backup outage, which is worse than the thing it's meant to catch.
# BACKUP_HEARTBEAT_URL is deliberately NOT read from .env (see
# .env.example's entry for it) — set it in root's crontab env or
# /etc/deltadewa/backup.env instead (RUNBOOK §9/§10).
#
# "Never fails the job" must not mean "never visible" (#252) — a curl 400
# used to disappear into stderr of a root cron nobody tails, so broken
# monitoring was itself unmonitored. On failure this now also records a
# marker in BACKUP_HEARTBEAT_STATUS_FILE that the weekly digest reads and
# surfaces (deltadewa.reporting.weekly_report); a later successful ping
# clears it, so a one-off blip doesn't alarm forever. See RUNBOOK.md §13.
ping_heartbeat() {
    if [ -z "${BACKUP_HEARTBEAT_URL:-}" ]; then
        echo "backup-exports: BACKUP_HEARTBEAT_URL not configured, skipping heartbeat ping"
        return 0
    fi
    # `if ! curl ...` is exempt from `set -e` (a command that's the
    # condition of an `if` never triggers it), so a ping hiccup logs and
    # falls through rather than aborting a backup that actually succeeded.
    if curl -fsS --max-time 10 -o /dev/null "${BACKUP_HEARTBEAT_URL}"; then
        rm -f "${BACKUP_HEARTBEAT_STATUS_FILE}" || true
    else
        echo "backup-exports: heartbeat ping failed" >&2
        # Best-effort: a failure writing this marker (e.g. a permissions
        # hiccup) must not itself abort a backup that already succeeded,
        # same spirit as the ping failure it's recording.
        printf '{"failed_at": "%s", "url_var": "BACKUP_HEARTBEAT_URL"}\n' \
            "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
            > "${BACKUP_HEARTBEAT_STATUS_FILE}" 2>/dev/null || true
    fi
    return 0
}

# On the clean-tree (nothing-to-commit) path, verify the remote actually
# has what we think it has before pinging the heartbeat (#252). An
# unchanged working tree only means there's nothing NEW to push — it says
# nothing about whether a PREVIOUS run's push actually landed. Before
# this, every no-op run pinged unconditionally, so a push that silently
# failed to land (and then stopped generating new local changes to flag
# it) could report green indefinitely. Reachability failure and a real
# SHA mismatch are both treated as fatal, not just "skip the ping" — a
# broken remote or an unlanded push is exactly the outage this
# dead-man's-switch exists to catch.
verify_remote_matches_head() {
    local local_head
    local remote_head
    # Declared and assigned separately (not `local x=$(...)`) — bash's
    # `local` swallows the command substitution's own exit status when
    # combined on one line, which would defeat the `if !` check below.
    if ! local_head="$(git rev-parse HEAD 2>/dev/null)"; then
        echo "backup-exports: no commits yet in exports/.git to verify, not pinging heartbeat" >&2
        return 1
    fi
    if ! remote_head="$(git ls-remote --exit-code origin main 2>/dev/null | cut -f1)"; then
        echo "backup-exports: could not reach origin to verify remote HEAD, not pinging heartbeat" >&2
        return 1
    fi
    if [ "${remote_head}" != "${local_head}" ]; then
        echo "backup-exports: remote main (${remote_head}) does not match local HEAD (${local_head}) — an earlier push did not land" >&2
        return 1
    fi
    return 0
}

# #301: stage a copy of config/ips.yaml under exports/config-backup/
# before `git add -A` picks it up below, so the nightly push carries the
# program's real policy alongside its state — see the header comment
# above and SECURITY.md for why that's safe to push to this private
# remote. Content-addressed, not run-timestamped: the manifest this
# writes only changes when the policy's bytes (or the checked-out app
# version) actually change, so an unmodified policy leaves the working
# tree exactly as clean as it was before this existed — the #252
# no-op/remote-verification path above must keep seeing "nothing to
# commit" on an ordinary night.
#
# A missing config/ips.yaml (e.g. a fresh checkout before the operator
# has populated it) warns and marks, but never aborts: this is a backup
# of program_state.json too, and a policy problem must not take that
# down or trip the backup dead-man's-switch — the wrong alarm for the
# wrong condition. The marker is cleared as soon as a real policy file
# is found again, so it doesn't linger past the condition it describes.
POLICY_SRC="${REPO_DIR}/config/ips.yaml"
POLICY_BACKUP_DIR="${EXPORTS_DIR}/config-backup"
POLICY_DEST="${POLICY_BACKUP_DIR}/ips.yaml"
POLICY_MANIFEST="${POLICY_BACKUP_DIR}/MANIFEST.json"
POLICY_MISSING_MARKER="${POLICY_BACKUP_DIR}/POLICY-MISSING.txt"

# Print the commit sha a checkout's `.git` directory points at, or
# "unknown". Plain file reads only — see the note in stage_policy_snapshot.
read_checkout_commit() {
    local git_dir="$1" head ref sha
    if [ ! -f "${git_dir}/HEAD" ]; then
        echo "unknown"
        return 0
    fi
    head="$(head -1 "${git_dir}/HEAD" 2>/dev/null)"
    case "${head}" in
        "ref: "*)
            ref="${head#ref: }"
            sha=""
            if [ -f "${git_dir}/${ref}" ]; then
                sha="$(head -1 "${git_dir}/${ref}" 2>/dev/null)"
            elif [ -f "${git_dir}/packed-refs" ]; then
                sha="$(
                    awk -v r="${ref}" '$2 == r { print $1; exit }' \
                        "${git_dir}/packed-refs"
                )"
            fi
            ;;
        *) sha="${head}" ;;
    esac
    if printf '%s' "${sha}" | grep -Eq '^([0-9a-f]{40}|[0-9a-f]{64})$'; then
        echo "${sha}"
    else
        echo "unknown"
    fi
}

stage_policy_snapshot() {
    mkdir -p "${POLICY_BACKUP_DIR}"

    if [ ! -f "${POLICY_SRC}" ]; then
        echo "backup-exports: ${POLICY_SRC} not found, config-backup/ not updated this run" >&2
        if [ ! -f "${POLICY_MISSING_MARKER}" ]; then
            printf 'config/ips.yaml was not found on this host as of %s.\nThe policy snapshot in this directory (if any) is from an earlier run and may be stale.\n' \
                "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
                > "${POLICY_MISSING_MARKER}"
        fi
        return 0
    fi
    rm -f "${POLICY_MISSING_MARKER}"

    # sha256sum (GNU coreutils, the droplet's Ubuntu image) or shasum
    # (macOS, used by this suite's own tests) — whichever is present.
    local policy_sha256
    if command -v sha256sum >/dev/null 2>&1; then
        policy_sha256="$(sha256sum "${POLICY_SRC}" | cut -d' ' -f1)"
    elif command -v shasum >/dev/null 2>&1; then
        policy_sha256="$(shasum -a 256 "${POLICY_SRC}" | cut -d' ' -f1)"
    else
        policy_sha256="unavailable"
    fi

    # The checked-out app's own version, read from a plain file — never
    # `git describe`/`git log` against REPO_DIR: that's a `deploy`-owned
    # checkout and this cron runs as root, which is exactly the dubious-
    # ownership trap #237 exists to avoid, from the other direction.
    local app_version="unknown"
    if [ -f "${REPO_DIR}/pyproject.toml" ]; then
        app_version="$(
            sed -n 's/^version *= *"\(.*\)"/\1/p' "${REPO_DIR}/pyproject.toml" \
                | head -1
        )"
        [ -n "${app_version}" ] || app_version="unknown"
    fi

    # The commit that checkout is on (#450). `app_version` alone cannot
    # promise a tag exists (0.9.2 was deployed from main and never tagged),
    # and one version string spans many commits between tags, so the
    # restore in RUNBOOK §7 prefers this. Read straight out of `.git` as
    # plain files, for the same no-git-against-REPO_DIR reason as above:
    # HEAD is either a bare sha (detached, e.g. a tag checkout) or a
    # `ref: refs/heads/X` line, resolved through the loose ref and then
    # packed-refs. Anything else (a worktree's `.git` file, a missing or
    # malformed ref) is "unknown" — recorded as unknown, never guessed.
    local git_commit
    git_commit="$(read_checkout_commit "${REPO_DIR}/.git")"

    # policy_changed_at tracks the last run whose sha256 actually
    # differed from the previous manifest — not "last run", which would
    # just repeat today's date every night regardless of whether the
    # policy moved, defeating the point of asking "how stale is this."
    local old_sha256=""
    local policy_changed_at
    if [ -f "${POLICY_MANIFEST}" ]; then
        old_sha256="$(
            sed -n 's/.*"sha256": *"\([^"]*\)".*/\1/p' "${POLICY_MANIFEST}"
        )"
    fi
    if [ "${old_sha256}" = "${policy_sha256}" ] && [ -f "${POLICY_MANIFEST}" ]; then
        policy_changed_at="$(
            sed -n 's/.*"policy_changed_at": *"\([^"]*\)".*/\1/p' "${POLICY_MANIFEST}"
        )"
    else
        policy_changed_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    fi

    cp "${POLICY_SRC}" "${POLICY_DEST}"

    # Written to a tmp file and compared before replacing the tracked
    # manifest — see the no-churn note above the function.
    local tmp_manifest
    tmp_manifest="$(mktemp)"
    printf '{\n  "written_by": "backup-exports.sh",\n  "source": "config/ips.yaml",\n  "sha256": "%s",\n  "app_version": "%s",\n  "git_commit": "%s",\n  "policy_changed_at": "%s"\n}\n' \
        "${policy_sha256}" "${app_version}" "${git_commit}" \
        "${policy_changed_at}" \
        > "${tmp_manifest}"
    if ! cmp -s "${tmp_manifest}" "${POLICY_MANIFEST}" 2>/dev/null; then
        mv "${tmp_manifest}" "${POLICY_MANIFEST}"
    else
        rm -f "${tmp_manifest}"
    fi
}

# #320: build (or reuse) the single encrypted archive that is the only
# thing exports/.git tracks — see the header comment for why this
# exists at all, and CONTENT_SHA_MARKER below for why it isn't rebuilt
# on every run regardless of whether anything changed.
ARCHIVE_NAME="exports.tar.age"
ARCHIVE_DEST="${EXPORTS_DIR}/${ARCHIVE_NAME}"
# Local bookkeeping only — never committed (see the .gitignore this
# function writes) and never needed to restore anything; a fresh clone
# missing this file just means "treat as changed" on the next run, which
# is always a safe, correct thing to do.
CONTENT_SHA_MARKER="${EXPORTS_DIR}/.backup-content-sha256"

stage_encrypted_snapshot() {
    # Untracks everything except itself and the archive -- written every
    # run (cheap, and self-healing if a future change ever adds a new
    # top-level path here that should never be committed raw). A stray
    # `git add -A` below can then never pick up a raw file by accident,
    # no matter what stage_policy_snapshot or the running app just wrote
    # into exports/.
    cat > "${EXPORTS_DIR}/.gitignore" <<'EOF'
# Written by ops/backup-exports.sh (#320) -- do not hand-edit. Only the
# encrypted snapshot is tracked; everything else here is either this
# repo's own git metadata or the live app's on-disk state, never
# committed in the clear.
*
!.gitignore
!exports.tar.age
EOF

    # One-time migration, safe to run every night forever: once nothing
    # but .gitignore/exports.tar.age is tracked, this finds nothing and
    # costs nothing. Removes from the INDEX only (--cached) -- the
    # working-tree files (program_state.json and friends) are the
    # running app's actual state and must never be touched here.
    local tracked_raw_files
    tracked_raw_files="$(
        git ls-files 2>/dev/null | grep -v -x -e '.gitignore' -e "${ARCHIVE_NAME}" || true
    )"
    if [ -n "${tracked_raw_files}" ]; then
        echo "backup-exports: untracking pre-#320 raw files (their plaintext content stays in this repo's history, per SECURITY.md's #245 precedent -- nothing here rewrites it)" >&2
        echo "${tracked_raw_files}" | xargs -r git rm -r --cached -q --
    fi

    # Hash the file *contents* directly (path + sha256 of each file,
    # sorted by path, then hashed as one listing) -- deliberately NOT a
    # hash of a tar built from them. A tar archive embeds each entry's
    # mtime, and stage_policy_snapshot() above re-`cp`s config-backup/
    # ips.yaml on every run even when its bytes are unchanged (a fresh
    # mtime every night) -- an mtime-sensitive hash would see "changed"
    # every single night regardless of whether anything actually was,
    # defeating the whole point of this check. This is unaffected by
    # mtime, permissions, or which tar implementation later builds the
    # real archive -- only file paths and their bytes feed it.
    local sha_tool=""
    if command -v sha256sum >/dev/null 2>&1; then
        sha_tool="sha256sum"
    elif command -v shasum >/dev/null 2>&1; then
        sha_tool="shasum -a 256"
    fi

    local new_sha256=""
    if [ -n "${sha_tool}" ]; then
        # shellcheck disable=SC2086 -- ${sha_tool} is deliberately
        # unquoted: "shasum -a 256" must split into two argv words.
        new_sha256="$(
            find "${EXPORTS_DIR}" -mindepth 1 -type f \
                ! -path "${EXPORTS_DIR}/.git*" \
                ! -name "${ARCHIVE_NAME}" \
                ! -name '.gitignore' \
                ! -name '.backup-content-sha256' \
                -print0 \
                | sort -z \
                | xargs -0 ${sha_tool} \
                | ${sha_tool} \
                | cut -d' ' -f1
        )"
    fi

    local old_sha256=""
    if [ -f "${CONTENT_SHA_MARKER}" ]; then
        old_sha256="$(cat "${CONTENT_SHA_MARKER}")"
    fi

    if [ -n "${new_sha256}" ] && [ "${new_sha256}" = "${old_sha256}" ]; then
        echo "backup-exports: content unchanged since last run, reusing exports.tar.age"
        return 0
    fi

    # Only now is the actual tar built and encrypted -- its own mtimes/
    # ordering don't matter here, since nothing downstream ever diffs
    # its bytes; the change decision above already happened on content
    # alone. Written to a temp file and moved into place, not `-o` on
    # the real destination directly, so a killed-mid-run process can
    # never leave a half-written, corrupt archive as the thing that gets
    # committed.
    #
    # -R/--recipients-file: one or more age public keys, one per line
    # (comments and blank lines ignored) -- any ONE of their matching
    # private keys can decrypt the result (#320's two-recipient escrow;
    # see the header comment and docs/continuity-annex.md).
    local tmp_archive
    tmp_archive="$(mktemp)"
    tar --exclude='.git' --exclude="${ARCHIVE_NAME}" --exclude='.gitignore' \
        --exclude='.backup-content-sha256' \
        -C "${EXPORTS_DIR}" -cf - . \
        | age -R "${BACKUP_AGE_RECIPIENTS_FILE}" -o "${tmp_archive}"
    mv "${tmp_archive}" "${ARCHIVE_DEST}"

    if [ -n "${new_sha256}" ]; then
        printf '%s\n' "${new_sha256}" > "${CONTENT_SHA_MARKER}"
    fi
}

# 9d.3 (#445): exports/history/ is the one thing in exports/ that cannot be
# rebuilt, so check it is whole before archiving it. `history_cli check`
# grades it as /health does: exit 0 nothing degrades; 10 something to do, but
# every file is whole (a late mark), so the backup still runs; 20 a file is unreadable,
# lost records or holds one twice. Those three codes are distinct from every
# way the check can fail to run (Python exits 1 on a crash, argparse 2 on an
# image that predates `check`, Docker 125-127), so no failure passes for a
# whole history. On 20, or when the check could not run at all, this keeps the last good archive (nothing is committed or pushed) and
# does not ping, so the backup heartbeat is what reports the damage: a
# backup that carried on would replace the last good copy with the damaged
# one. The check runs in the jobs container because the program's Python
# lives there, not on the host. Nothing of this script's own environment
# (BACKUP_REMOTE, BACKUP_HEARTBEAT_URL) is passed into it: compose.yaml's
# jobs service names its variables, and none of them is one of these.
history_check() {
    if [ -n "${BACKUP_HISTORY_CHECK:-}" ]; then
        "${BACKUP_HISTORY_CHECK}"
        return
    fi
    (
        cd "${REPO_DIR}" \
            && docker compose run --rm --no-deps -T jobs \
                python -m deltadewa.history_cli check
    )
}

require_whole_history() {
    local status=0
    history_check || status=$?
    case "${status}" in
        0 | 10)
            return 0
            ;;
        20)
            echo "backup-exports: the position history is damaged (see the history_cli lines above); keeping the last good archive, not pinging heartbeat — restore it as RUNBOOK §7 says" >&2
            ;;
        *)
            echo "backup-exports: the position history could not be checked (exit ${status}); keeping the last good archive, not pinging heartbeat" >&2
            ;;
    esac
    return 1
}

if ! require_whole_history; then
    exit 1
fi

cd "${EXPORTS_DIR}"

if [ ! -d .git ]; then
    echo "backup-exports: initializing exports/ as its own git repo" >&2
    git init -q
    git checkout -q -b main
fi

# Reconcile the origin remote on every run, not just at first init — a
# stale/incorrect origin (e.g. left over from a manual restore that used
# a different URL form than BACKUP_REMOTE — see RUNBOOK.md §10's
# Remote-URL note) used to go unnoticed and unfixed indefinitely (#243).
# Same `if` exemption from `set -e` as ping_heartbeat() above: a failed
# `git remote get-url` (no remote configured yet) is the expected
# first-init case, not an error.
if git remote get-url origin >/dev/null 2>&1; then
    CURRENT_REMOTE="$(git remote get-url origin)"
    if [ "${CURRENT_REMOTE}" != "${BACKUP_REMOTE}" ]; then
        echo "backup-exports: origin remote changed (${CURRENT_REMOTE} -> ${BACKUP_REMOTE}), updating" >&2
        git remote set-url origin "${BACKUP_REMOTE}"
    fi
else
    git remote add origin "${BACKUP_REMOTE}"
fi

# Set on every run, not just init — a restored `git clone` (RUNBOOK §7)
# carries no local identity, and a commit without one fails on a box with
# no global git config either.
git config user.email "deltadewa-backup@localhost"
git config user.name "deltadewa-backup"

stage_policy_snapshot
stage_encrypted_snapshot

git add -A

if [ -z "$(git status --porcelain)" ]; then
    echo "backup-exports: nothing to commit, exports/ unchanged"
    if verify_remote_matches_head; then
        ping_heartbeat
        exit 0
    fi
    exit 1
fi

git commit -q -m "backup: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
git push origin HEAD:main
echo "backup-exports: pushed $(git rev-parse --short HEAD)"
ping_heartbeat
