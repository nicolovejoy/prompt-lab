#!/bin/bash
# handoff.sh — cross-repo coordination log writer (issue #7).
#
# Wraps the git repo at ~/src/.handoff (override with HANDOFF_REPO). Provides an
# atomic append+push, a deferred sync, and a time-boxed best-effort pull for the
# session-start hook. Portable to macOS bash 3.2 + BSD userland (no flock, no
# `timeout`/`gtimeout`, no associative arrays).
#
#   handoff.sh append <file> <text>   # add entry to top of ## Active, commit, push
#   handoff.sh archive <file> <match> [<match>...] <outcome>
#                                     # move entries from ## Active to the top of
#                                     # ## Archived with a one-line outcome, commit, push
#   handoff.sh sync                   # commit any pending change, pull-rebase, push
#   handoff.sh pull                   # best-effort time-boxed pull; ALWAYS exits 0
#
# Exit codes: 0 ok | 3 conflict (kept local, not pushed) | 4 offline/push-failed
#             (kept local) | 5 lock timeout | 6 repo unwritable | 64 usage. `pull` is exempt — always 0.
#
# Design + pressure test: docs/handoff-repo-plan.md, workflow/handoff-sim/.
set -u

REPO="${HANDOFF_REPO:-$HOME/src/.handoff}"
LOCKDIR="$REPO/.handoff.lock.d"
LOCK_STALE_SECS=120          # reclaim a lock older than this (a crashed run)
PULL_TIMEOUT_SECS=3          # cap on the hook pull (hook budget is 5s) — never block a session

git_h() { git -C "$REPO" "$@"; }

# --- Portable mutex via atomic mkdir, with stale-lock recovery. ----------------
# Returns 1 on real contention (timeout), 2 when the lock dir cannot be created
# at all — e.g. a sandbox with no writable root over $REPO. mkdir failing
# while no lock dir exists is not contention; three in a row (a release racing
# the check can explain one) means the repo is unwritable, and reporting that as
# LOCK-TIMEOUT sent two agents hunting for a lock that never existed.
LOCK_ERR=""
acquire_lock() {
  local tries=0 absent=0
  until LOCK_ERR="$(mkdir "$LOCKDIR" 2>&1)"; do
    if [ ! -e "$LOCKDIR" ]; then
      absent=$((absent + 1))
      [ "$absent" -ge 3 ] && return 2
      sleep 0.1
      continue
    fi
    absent=0
    # Reclaim a stale lock left by a crashed run (older than LOCK_STALE_SECS).
    if [ -d "$LOCKDIR" ] && [ -z "$(find "$LOCKDIR" -prune -mmin -"$(( (LOCK_STALE_SECS + 59) / 60 ))" 2>/dev/null)" ]; then
      rmdir "$LOCKDIR" 2>/dev/null || true
      continue
    fi
    tries=$((tries + 1))
    [ "$tries" -ge 100 ] && return 1   # ~10s at 0.1s
    sleep 0.1
  done
  # Keep the lock dir EMPTY: `git add -A` skips empty dirs, so a held lock never
  # pollutes a `sync` commit. Stale recovery keys off the dir's mtime, not a pid.
  return 0
}
release_lock() { rmdir "$LOCKDIR" 2>/dev/null || true; }

# --- Portable timeout: background the command, watchdog escalates TERM→KILL. ---
run_timeout() {
  local secs="$1"; shift
  "$@" & local pid=$!
  ( sleep "$secs"; kill -TERM "$pid" 2>/dev/null; sleep 2; kill -KILL "$pid" 2>/dev/null ) & local w=$!
  wait "$pid" 2>/dev/null; local rc=$?
  kill -TERM "$w" 2>/dev/null; wait "$w" 2>/dev/null
  return $rc
}

# --- Insert text as a new entry at the TOP of the ## Active section. -----------
#     Honors the files' newest-first convention; falls back to EOF if no such
#     header exists. Uses a head/tail split (NOT awk -v) so multi-line entries
#     work — BSD awk rejects embedded newlines in a -v variable.
insert_after_active() {
  local file="$1" text="$2" tmp line
  tmp="$file.handoff.tmp.$$"
  line="$(grep -n '^## Active' "$file" 2>/dev/null | head -1 | cut -d: -f1)"
  if [ -n "$line" ]; then
    { head -n "$line" "$file"; printf '\n%s\n' "$text"; tail -n +"$((line + 1))" "$file"; } > "$tmp" \
      && mv "$tmp" "$file" || { rm -f "$tmp"; return 1; }
  else
    printf '\n%s\n' "$text" >> "$file"
  fi
}

# --- Take the lock or exit: 6 when the repo cannot be written, 5 on contention.
lock_or_exit() {
  acquire_lock; local lrc=$?
  if [ "$lrc" -eq 2 ]; then
    echo "handoff: cannot write to $REPO (sandbox or permissions, not a lock): ${LOCK_ERR:-mkdir failed}" >&2; exit 6
  elif [ "$lrc" -ne 0 ]; then
    echo "LOCK-TIMEOUT: another handoff write is in progress." >&2; exit 5
  fi
  trap release_lock EXIT
}

# --- The `### ` headlines inside ## Active, one per line as "<line number>\t<headline>".
#     A header inside a code fence is body text, not a header: entries quote
#     chart files and shell output whose lines start with `#`. Exits 3 when a
#     fence is still open at the end of the file: every header after it would
#     read as body text, so the listing cannot be trusted.
#     session-context.sh applies the same fence rule when it counts entries;
#     keep the two in step.
active_headlines() {
  awk '
    /^[ \t]*(```|~~~)/ { fence = !fence; next }
    fence { next }
    /^## / { active = (!seen && /^## Active/); if (active) seen = 1; next }
    active && /^### / { print NR "\t" $0 }
    END { if (fence) exit 3 }
  ' "$1"
}

# --- Move the entries whose headline line numbers are in $3 from ## Active to
#     the top of ## Archived, each followed by the outcome in $2. Adds the
#     ## Archived header when the file has none. Writes nothing unless every
#     requested entry was found (same fence rule as active_headlines).
archive_entries() {
  local file="$1" tmp="$1.handoff.tmp.$$"
  HANDOFF_OUTCOME="$2" awk -v picks="$3" '
    function emit(   k, j) {
      for (k = 1; k <= nent; k++) {
        if (!lastblank) print ""
        for (j = estart[k]; j <= elast[k]; j++) print L[j]
        print ""; print outcome; lastblank = 0
      }
    }
    BEGIN { want = split(picks, p, " "); for (i = 1; i <= want; i++) pick[p[i]] = 1
            outcome = ENVIRON["HANDOFF_OUTCOME"] }
    { L[NR] = $0 }
    END {
      for (i = 1; i <= NR; i++) {
        line = L[i]
        if (line ~ /^[ \t]*(```|~~~)/) fence = !fence
        else if (!fence && line ~ /^## /) {
          cur = 0
          active = (!seen && line ~ /^## Active/); if (active) seen = 1
          if (!arch && line ~ /^## Archived/) arch = i
        } else if (!fence && line ~ /^### /) {
          cur = 0
          if (active && (i in pick)) { cur = ++nent; estart[cur] = i }
        }
        if (cur) { moved[i] = 1; if (line !~ /^[ \t]*$/) elast[cur] = i }
      }
      if (fence || nent != want) exit 1
      lastblank = 1
      for (i = 1; i <= NR; i++) {
        if (!moved[i]) { print L[i]; lastblank = (L[i] ~ /^[ \t]*$/) }
        if (i == arch) {
          emit()
          if (i < NR && L[i + 1] !~ /^[ \t]*$/) { print ""; lastblank = 1 }
        }
      }
      if (!arch) { if (!lastblank) print ""; print "## Archived"; lastblank = 0; emit() }
    }
  ' "$file" > "$tmp" && mv "$tmp" "$file" || { rm -f "$tmp"; return 1; }
}

# --- Rebase local commit(s) onto remote, then push. Distinguish a real merge
#     conflict (rebase in progress) from an unreachable remote (offline). -------
sync_push() {
  local tries=0
  while :; do
    if ! git_h pull --rebase --quiet 2>/dev/null; then
      if [ -d "$REPO/.git/rebase-merge" ] || [ -d "$REPO/.git/rebase-apply" ]; then
        git_h rebase --abort >/dev/null 2>&1 || true
        echo "CONFLICT: rebase failed; local commit kept, not pushed. Resolve manually in $REPO." >&2
        return 3
      fi
      echo "OFFLINE: remote unreachable; local commit kept, not pushed. Re-run 'handoff.sh sync' later." >&2
      return 4
    fi
    if git_h push --quiet 2>/dev/null; then
      return 0
    fi
    tries=$((tries + 1))
    if [ "$tries" -ge 3 ]; then
      echo "PUSH-FAILED after retries; local commit kept. Re-run 'handoff.sh sync' later." >&2
      return 4
    fi
  done
}

[ -d "$REPO/.git" ] || { echo "handoff: $REPO is not a git repo (run the issue #7 baseline import first)" >&2; exit 64; }

cmd="${1:-}"; shift 2>/dev/null || true
case "$cmd" in
  append)
    file="${1:?usage: handoff.sh append <file> <text>}"
    text="${2:?usage: handoff.sh append <file> <text>}"
    [ -f "$REPO/$file" ] || { echo "handoff: no such file: $file" >&2; exit 64; }
    lock_or_exit
    insert_after_active "$REPO/$file" "$text" || { echo "handoff: failed to write entry into $file" >&2; exit 1; }
    git_h add "$file"
    if ! git_h commit -m "handoff: append to $file" --quiet; then
      echo "handoff: nothing committed for $file (entry not written?)" >&2; exit 1
    fi
    sync_push; rc=$?
    # The note is durable; a live session in the target repo will not see it
    # until its next start. Say so here, at the moment of use, so the rule
    # costs no standing context (2026-12-03). Only when the push landed: a
    # nudge about a note the other side cannot pull yet is worse than none.
    if [ "$rc" -eq 0 ]; then
      headline="$(printf '%s\n' "$text" | grep -m1 '^### ' | sed 's/^### //')"
      echo "NUDGE: if the target repo has a live session (ListAgents), send it one line with SendMessage: \"New handoff note: ${headline:-see $file}\". Never the body. Do not reply to a nudge that asks nothing."
    fi
    exit $rc
    ;;
  archive)
    usage="usage: handoff.sh archive <file> <match> [<match>...] <outcome>"
    [ "$#" -ge 3 ] || { echo "$usage" >&2; exit 64; }
    file="$1"; outcome="${!#}"
    [ -f "$REPO/$file" ] || { echo "handoff: no such file: $file" >&2; exit 64; }
    # The outcome is written into the file as one line. A second line could
    # carry a `### ` headline and forge an entry.
    case "$outcome" in
      ''|*$'\n'*|*$'\r'*) echo "handoff: the outcome must be one non-empty line. $usage" >&2; exit 64 ;;
      '#'*|'```'*|'~~~'*) echo "handoff: the outcome must not start with '#' or a code fence. $usage" >&2; exit 64 ;;
    esac
    lock_or_exit
    # Never edit on top of a half-finished rebase: the commit would land on a
    # detached HEAD and the next abort would drop it.
    if [ -d "$REPO/.git/rebase-merge" ] || [ -d "$REPO/.git/rebase-apply" ]; then
      echo "CONFLICT: a rebase is in progress in $REPO. Resolve it there first. Nothing was archived." >&2; exit 3
    fi
    # The entry may have been posted from the other side since this clone last
    # pulled. Same pull as sync_push: no timeout that could kill git mid-rebase
    # and no autostash. A conflict is aborted and reported; any other failure
    # (offline, a dirty tree) falls through to the local copy, and sync_push
    # reports it after the commit.
    pull_note=""
    if ! git_h pull --rebase --quiet 2>/dev/null; then
      if [ -d "$REPO/.git/rebase-merge" ] || [ -d "$REPO/.git/rebase-apply" ]; then
        git_h rebase --abort >/dev/null 2>&1 || true
        echo "CONFLICT: rebase failed before archiving. Resolve manually in $REPO. Nothing was archived." >&2; exit 3
      fi
      pull_note="The pull before archiving failed (offline, or uncommitted changes in $REPO), so an entry posted from the other side may not be here yet."
    fi
    # Outside a code fence only: an entry may quote a conflict in a fenced block.
    if awk '/^[ \t]*(```|~~~)/{fence=!fence;next} !fence && /^(<<<<<<<|>>>>>>>) /{found=1} END{exit found ? 0 : 1}' "$REPO/$file"; then
      echo "CONFLICT: $file holds merge conflict markers. Resolve them in $REPO first. Nothing was archived." >&2; exit 3
    fi
    heads="$(active_headlines "$REPO/$file")" || {
      echo "handoff: could not read the entries in $file (a code fence is never closed). Fix the file in $REPO first. Nothing was archived." >&2; exit 1; }
    picks=""; picked=""; i=2
    while [ "$i" -lt "$#" ]; do
      match="${!i}"; i=$((i + 1))
      [ -n "$match" ] || { echo "handoff: empty match. $usage" >&2; exit 64; }
      hits="$(printf '%s\n' "$heads" | HANDOFF_MATCH="$match" awk '
        BEGIN { m = ENVIRON["HANDOFF_MATCH"] }
        { h = $0; sub(/^[0-9]+\t/, "", h); if (index(h, m)) print }')"
      n="$(printf '%s' "$hits" | grep -c '^[0-9]' || true)"
      if [ "$n" -ne 1 ]; then
        if [ "$n" -eq 0 ]; then
          echo "handoff: no Active entry in $file matches \"$match\". Active entries:" >&2
          printf '%s\n' "$heads" | cut -f2- >&2
          [ -n "$pull_note" ] && echo "$pull_note" >&2
        else
          echo "handoff: \"$match\" matches $n Active entries in $file; name one:" >&2
          printf '%s\n' "$hits" | cut -f2- >&2
        fi
        echo "Nothing was archived." >&2; exit 64
      fi
      ln="${hits%%$'\t'*}"
      case " $picks " in
        *" $ln "*) echo "handoff: two matches name the same entry: ${hits#*$'\t'}" >&2
                   echo "Nothing was archived." >&2; exit 64 ;;
      esac
      picks="$picks $ln"
      picked="$picked${hits#*$'\t'}"$'\n'
    done
    archive_entries "$REPO/$file" "$outcome" "$picks" || { echo "handoff: failed to archive in $file; nothing was changed" >&2; exit 1; }
    git_h add "$file"
    if ! git_h commit -m "handoff: archive in $file" --quiet; then
      echo "handoff: nothing committed for $file (entry not moved?)" >&2; exit 1
    fi
    printf '%s' "$picked" | sed 's/^### /ARCHIVED: /'
    sync_push; exit $?
    ;;
  sync)
    lock_or_exit
    # A run killed between writing its temp file and the rename leaves the
    # temp file in the repo. Never commit it.
    git_h add -A -- . ':(exclude)*.handoff.tmp.*'
    git_h diff --cached --quiet 2>/dev/null || git_h commit -m "handoff: sync" --quiet
    sync_push; exit $?
    ;;
  pull)
    # Best-effort, time-boxed, ALWAYS graceful — used by the session-start hook.
    # Never blocks a session and never fails it, even offline or mid-conflict.
    run_timeout "$PULL_TIMEOUT_SECS" git -C "$REPO" pull --rebase --autostash --quiet 2>/dev/null
    exit 0
    ;;
  *)
    echo "usage: handoff.sh {append <file> <text>|archive <file> <match> [<match>...] <outcome>|sync|pull}" >&2; exit 64 ;;
esac
