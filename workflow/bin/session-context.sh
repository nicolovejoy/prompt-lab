#!/bin/bash
# session-context.sh — print readup-style session context as plain text.
#
# Extracted from workflow/hooks/session-start.sh so both the Claude Code
# SessionStart hook (which JSON-wraps this output) and a direct /readup
# run can get the same context. Pure text out, no JSON.
#
# Silent (no output) if cwd doesn't look like a real project — avoids noise
# on quick launches in ~ or /tmp. Does NOT register a session row or run
# `git pull` — those stay behind the explicit /readup command.

set -u

CWD="$(pwd)"
HOME_SRC="$HOME/src"

# Guard: only run in real project dirs under ~/src/ that are git repos or
# Fossil checkouts. The Fossil case was added 2026-11-20: ear-worm sessions were
# starting with no context at all, because "not a git repo" meant "not a project".
# A repository git cannot read is a project too: it says so instead of printing
# nothing. git answers 128 both for "not a repository" and for a damaged one, so
# 128 only means "not a project" when no .git entry sits here or above.
case "$CWD" in
  "$HOME_SRC"/*) ;;
  *) exit 0 ;;
esac
VCS=git
GIT_RC=0
GIT_ERR="$(git -C "$CWD" rev-parse --is-inside-work-tree 2>&1 >/dev/null)" || GIT_RC=$?
if [ "$GIT_RC" -ne 0 ]; then
  SC_DIR="$(dirname "$(readlink -f "$0" 2>/dev/null || echo "$0")")"
  # shellcheck source=./_gc_project.sh
  [ -f "$SC_DIR/_gc_project.sh" ] && . "$SC_DIR/_gc_project.sh"
  if ! command -v gc_fossil_root >/dev/null 2>&1 || ! command -v gc_git_entry_root >/dev/null 2>&1; then
    # A partial install. Without the helper this cannot tell a Fossil checkout
    # or a damaged repository from a plain folder, and staying silent would
    # hide a real project.
    printf '%s' "Session-start context: not produced. $SC_DIR/_gc_project.sh is missing, broken or out of date, so this directory could not be checked for a Fossil checkout or an unreadable git repository. Reinstall the workflow scripts."
    exit 0
  fi
  if command -v git >/dev/null 2>&1 && { [ "$GIT_RC" -ne 128 ] || gc_git_entry_root "$CWD" >/dev/null; }; then
    printf '%s' "Session-start context: not produced. git could not read this checkout (exit $GIT_RC): $(printf '%s' "$GIT_ERR" | head -1). Commits and uncommitted files were NOT read; this is not a clean tree and not an empty project."
    exit 0
  fi
  gc_fossil_root "$CWD" >/dev/null || exit 0
  VCS=fossil
fi

PROJECT="$(basename "$CWD")"
TODAY="$(date "+%A, %B %-d, %Y")"

# Machine label, derived from hostname. Update the case below if you rename a host.
HOSTNAME_SHORT="$(hostname -s)"
case "$HOSTNAME_SHORT" in
  *[Mm]ini*) MACHINE="mini" ;;
  *[Mm][Bb][Pp]*|*[Mm]ac[Bb]ook*) MACHINE="laptop" ;;
  *) MACHINE="$HOSTNAME_SHORT" ;;
esac

# Last ended session for this project. A renamed project keeps its old rows
# under the old name (project_aliases, docs/alias-layer-plan.md), so the
# lookup covers the canonical name and every alias, as store.expand_project()
# does. songpath -> l6-music showed no last session until this (2026-12-01).
# A DB without the alias table falls back to the exact name.
_last_q="SELECT substr(summary, 1, 400) || '|' || ended_at FROM sessions WHERE project IN (%s) AND ended_at IS NOT NULL ORDER BY started_at DESC LIMIT 1;"
_canon="COALESCE((SELECT canonical FROM project_aliases WHERE alias='$PROJECT'), '$PROJECT')"
# shellcheck disable=SC2059
LAST_SUMMARY="$(sqlite3 "$HOME/.claude/prompt-history.db" \
  "$(printf "$_last_q" "SELECT $_canon UNION SELECT alias FROM project_aliases WHERE canonical = $_canon")" 2>/dev/null)" \
  || LAST_SUMMARY="$(sqlite3 "$HOME/.claude/prompt-history.db" \
  "$(printf "$_last_q" "'$PROJECT'")" 2>/dev/null)"

# Recent commits + working tree
VCS_NOTE=""
if [ "$VCS" = git ]; then
  RECENT_COMMITS="$(git -C "$CWD" log --oneline -5 2>/dev/null)"
  DIRTY="$(git -C "$CWD" status --short 2>/dev/null)"
elif command -v fossil >/dev/null 2>&1; then
  FOSSIL_OK=1
  FOSSIL_LOG="$(cd "$CWD" && fossil timeline -n 5 -t ci -F '%h %c' 2>/dev/null)" || FOSSIL_OK=0
  DIRTY="$(cd "$CWD" && fossil changes --differ --dotfiles 2>/dev/null)" || FOSSIL_OK=0
  if [ "$FOSSIL_OK" = 1 ]; then
    VCS_NOTE="Checkout: Fossil, not git. Use fossil commands here; git ones fail."
    # The last timeline line is a trailer ("+++ no more data (2) +++"), not a commit.
    RECENT_COMMITS="$(printf '%s\n' "$FOSSIL_LOG" | grep -Ev '^(\+\+\+|---) .* (\+\+\+|---)$')"
  else
    # A moved repository file or an older Fossil fails here. Say so: empty
    # sections would read as "no commits, clean tree".
    VCS_NOTE="Checkout: Fossil, not git. A fossil command failed, so recent commits and uncommitted files were NOT read."
    RECENT_COMMITS=""
    DIRTY=""
  fi
else
  # Say so. An empty section here would read as "no commits, clean tree".
  VCS_NOTE="Checkout: Fossil, not git. The fossil command is not installed, so recent commits and uncommitted files were NOT read."
  RECENT_COMMITS=""
  DIRTY=""
fi

# Bulletin headlines (skip silently if file missing)
BULLETIN="$(grep -E '^## ' "$HOME/src/prompt-lab/BULLETIN.md" 2>/dev/null | head -5)"

# Assemble context
CTX="Session-start context:

Today: $TODAY
Machine: $MACHINE
Project: $PROJECT
Working dir: $CWD
"

if [ -n "$VCS_NOTE" ]; then
  CTX+="$VCS_NOTE
"
fi

if [ -n "$LAST_SUMMARY" ]; then
  CTX+="
Last session: $LAST_SUMMARY
"
fi

if [ -n "$RECENT_COMMITS" ]; then
  CTX+="
Recent commits:
$RECENT_COMMITS
"
fi

if [ -n "$DIRTY" ]; then
  CTX+="
Uncommitted:
$DIRTY
"
fi

if [ -n "$BULLETIN" ]; then
  CTX+="
Cross-project bulletin (/bulletin for details):
$BULLETIN
"
fi

# --- Cross-repo handoff channel (issue #7) ------------------------------------
HANDOFF_DIR="${HANDOFF_DIR:-$HOME/src/.handoff}"
HANDOFF_BIN="${HANDOFF_BIN:-$HOME/.claude/bin/handoff.sh}"
# Headline-only injection (2026-09-13). Full `## Active` bodies were 193 KB /
# ~48K tokens across 14 channels at every session start — 99% of the hook's
# output — because entries are appended far more often than they are archived.
# Inject the dated `### ` headlines newer than HANDOFF_HEADLINE_DAYS plus a
# count; the body is one command away when a headline matters.
HANDOFF_HEADLINE_DAYS="${HANDOFF_HEADLINE_DAYS:-30}"
# Non-numeric input makes both `date -v-Nd` and `date -d "N days ago"` fail,
# collapsing HANDOFF_CUTOFF to empty and admitting every entry ever written —
# fall back to the 30d default instead.
case "$HANDOFF_HEADLINE_DAYS" in ''|*[!0-9]*) HANDOFF_HEADLINE_DAYS=30 ;; esac
# Cap (2026-12-03). Headline-only was still one line per active entry in every
# channel: about 60 lines in ibuild4you, most of them this repo's own outgoing
# notes or ones ending "nothing needed". Print only the fresh INCOMING
# headlines, newest HANDOFF_HEADLINE_MAX of them. The header carries every
# count, so what is not printed is still counted: a hidden entry shows up as
# a number, never as nothing.
# The filter drops only what it is sure of. A headline is dropped when its
# sender is exactly this project (`### <date> <project> → …`), or when it ends
# in "nothing needed" or "no reply needed". Everything else is kept: no arrow,
# an odd sender, and any recipient form (`garm/prompt-lab`, `all`), because a
# channel is a pairing and whatever this repo did not send was sent to it.
# "received" is not a drop word: "token not received" is an ask.
HANDOFF_HEADLINE_MAX="${HANDOFF_HEADLINE_MAX:-3}"
case "$HANDOFF_HEADLINE_MAX" in ''|*[!0-9]*) HANDOFF_HEADLINE_MAX=3 ;; esac
# Stale count (2026-12-14). Entries were appended and never archived: a thread
# that ended in "done, no reply needed" asked nothing, so nobody closed it.
# Count the Active entries older than HANDOFF_STALE_DAYS in each channel, in
# both directions (this repo's own notes too: the poster of a closing note is
# the one who archives). A number, never a headline or a body.
HANDOFF_STALE_DAYS="${HANDOFF_STALE_DAYS:-14}"
case "$HANDOFF_STALE_DAYS" in ''|*[!0-9]*) HANDOFF_STALE_DAYS=14 ;; esac
if [ -d "$HANDOFF_DIR/.git" ]; then
  # Pull BEFORE scanning. Gating the pull on having already matched a file is a
  # chicken-and-egg: a channel created by the other side does not exist in this
  # clone yet, so it can never match, so the pull never runs, so the file never
  # arrives. Hit for real 2026-08-21 — prompt-lab opened span-prompt-lab.md and
  # pushed it; the SPAN agent's hook reported "no span-* file exists, nothing
  # waiting for you" while the file sat on origin. That is this repo's signature
  # failure shape wearing a new hat: the check never looked, and reported
  # nothing found. Best-effort and time-boxed (handoff.sh pull always exits 0
  # and never blocks), so the cost of doing it unconditionally is a short
  # network call in repos that turn out to have no channel.
  [ -x "$HANDOFF_BIN" ] && "$HANDOFF_BIN" pull >/dev/null 2>&1
  MATCHED=""
  for f in "$HANDOFF_DIR"/*-*.md; do
    [ -e "$f" ] || continue
    # Case-sensitive by design: PROJECT is the cwd basename, so a repo living at
    # ~/src/SPAN matches `repos: [SPAN, …]` and not `[span, …]`.
    if head -5 "$f" | grep '^repos:' | grep -qw "$PROJECT"; then
      MATCHED="$MATCHED $f"
    fi
  done
  if [ -n "$MATCHED" ]; then
    HANDOFF_CUTOFF="$(date -v-"${HANDOFF_HEADLINE_DAYS}"d '+%Y-%m-%d' 2>/dev/null \
      || date -d "${HANDOFF_HEADLINE_DAYS} days ago" '+%Y-%m-%d')"
    HANDOFF_STALE_CUTOFF="$(date -v-"${HANDOFF_STALE_DAYS}"d '+%Y-%m-%d' 2>/dev/null \
      || date -d "${HANDOFF_STALE_DAYS} days ago" '+%Y-%m-%d')"
    HANDOFF_ASKS=""; HANDOFF_QUIET=""; HANDOFF_STALE_ANY=""; HANDOFF_UNREAD=""
    for f in $MATCHED; do
      # Only `### ` lines inside `## Active`; date is the first token after `### `.
      # A header inside a code fence is body text. Same rule as active_headlines
      # in handoff.sh, so what is counted here is what `archive` can close.
      HEADLINES="$(awk '/^[ \t]*(```|~~~)/{fence=!fence;next} fence{next} /^## Active/{a=1;next} /^## /{a=0} a && /^### /' "$f")"
      # A fence that is never closed hides every header after it. That is
      # "could not read", never "no entries": name the channel and count nothing.
      if awk '/^[ \t]*(```|~~~)/{fence=!fence} END{exit fence ? 0 : 1}' "$f"; then
        HANDOFF_UNREAD+="${HANDOFF_UNREAD:+, }$(basename "$f" .md)"
        continue
      fi
      [ -n "$HEADLINES" ] || continue
      TOTAL="$(printf '%s\n' "$HEADLINES" | wc -l | tr -d ' ')"
      # substr($0,5,10) assumes `### YYYY-MM-DD …`; a `### ` line that doesn't
      # start with a date there is compared as raw text against HANDOFF_CUTOFF
      # and may be silently included or excluded rather than erroring.
      FRESH="$(printf '%s\n' "$HEADLINES" | awk -v c="$HANDOFF_CUTOFF" 'substr($0,5,10) >= c')"
      FRESH_N="$(printf '%s' "$FRESH" | grep -c '^### ' || true)"
      # Only headlines that carry a date are graded: an undated `### ` line
      # compared as text would read as old or new by accident. An empty
      # cutoff (both `date` forms failed) counts nothing rather than everything.
      STALE_N=0
      [ -n "$HANDOFF_STALE_CUTOFF" ] && STALE_N="$(printf '%s\n' "$HEADLINES" | awk -v c="$HANDOFF_STALE_CUTOFF" '
        /^### [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]/ && substr($0,5,10) < c { n++ }
        END { print n + 0 }')"
      STALE_NOTE=""
      if [ "$STALE_N" -gt 0 ]; then
        STALE_NOTE=", $STALE_N older than ${HANDOFF_STALE_DAYS}d"; HANDOFF_STALE_ANY=1
      fi
      ASKS="$(printf '%s\n' "$FRESH" | awk -v p="$PROJECT" '
        !/^### / { next }
        tolower($0) ~ /(nothing needed|no reply needed)[.!]?[ \t]*$/ { next }
        {
          n = split($0, side, "→")
          if (n >= 2) {
            m = split(side[1], w, /[ \t]+/)
            # w[1] is "###", w[2] the date, the rest the sender.
            if (m == 3 && w[3] == p) next
            if (m == 4 && w[3] == p && w[4] == "") next
          }
          print
        }')"
      ASKS_N="$(printf '%s' "$ASKS" | grep -c '^### ' || true)"
      # Newest first by the date in the headline, whatever order the file is in.
      SHOWN="$(printf '%s\n' "$ASKS" | grep '^### ' | sort -r -s -k2,2 | head -n "$HANDOFF_HEADLINE_MAX")"
      # One short line per channel with an ask; channels with none share one
      # line below. The header used to repeat the how-to-read text per channel,
      # which cost more than the headlines it introduced.
      if [ -n "$SHOWN" ]; then
        HANDOFF_ASKS+="$(basename "$f"): $TOTAL active entries, $FRESH_N newer than ${HANDOFF_HEADLINE_DAYS}d, $ASKS_N incoming$STALE_NOTE
$SHOWN
"
      else
        HANDOFF_QUIET+="${HANDOFF_QUIET:+, }$(basename "$f" .md) ($TOTAL active, $FRESH_N newer than ${HANDOFF_HEADLINE_DAYS}d$STALE_NOTE)"
      fi
    done
    if [ -n "$HANDOFF_ASKS$HANDOFF_QUIET$HANDOFF_UNREAD" ]; then
      CTX+="
Cross-repo handoff (incoming headlines newer than ${HANDOFF_HEADLINE_DAYS}d, newest $HANDOFF_HEADLINE_MAX per channel; not shown: this repo's own notes and ones ending 'nothing needed' or 'no reply needed'):
$HANDOFF_ASKS"
      [ -n "$HANDOFF_QUIET" ] && CTX+="No incoming headline newer than ${HANDOFF_HEADLINE_DAYS}d to show (older active entries are counted, not read) in: $HANDOFF_QUIET
"
      CTX+="Read a channel's Active section only when acting on it: awk '/^## Active/{a=1} /^## Archived/{a=0} a' ~/src/.handoff/<channel>.md; reply via 'handoff.sh append'.
"
      [ -n "$HANDOFF_UNREAD" ] && CTX+="⚠️ Could not read (a code fence is never closed, so entries were NOT counted; fix the file in ~/src/.handoff): $HANDOFF_UNREAD
"
      [ -n "$HANDOFF_STALE_ANY" ] && CTX+="Active entries older than ${HANDOFF_STALE_DAYS}d are counted above. Close what is finished: handoff.sh archive <channel>.md \"<date and subject>\" \"Resolved: <outcome>\".
"
    fi
  fi
fi

# Turso staleness check. The async sync runs at most once per 8h and only when
# the machine is in use, and it runs AFTER this hook — so a merely-old stamp
# usually means "machine was idle" and the sync is about to catch up (a >24h
# mtime check here warned on exactly that, falsely). Real breakage = attempts
# are happening and failing: the newest log line isn't an ok. Warn only when
# the stamp is ≥48h old AND the most recent logged attempt didn't succeed.
TURSO_STAMP="$HOME/.claude/.turso-last-sync"
TURSO_LOG="$HOME/.claude/.turso-last-sync.log"
if [ -f "$TURSO_STAMP" ] && [ -z "$(find "$TURSO_STAMP" -mmin -2880 2>/dev/null)" ] \
   && [ -f "$TURSO_LOG" ]; then
  TURSO_LAST_LINE="$(tail -1 "$TURSO_LOG" 2>/dev/null)"
  case "$TURSO_LAST_LINE" in
    *" ok: "*) : ;;  # newest attempt succeeded — stale stamp is just idle time
    "") : ;;         # empty log — nothing attempted, nothing to diagnose
    *)
      LAST_SYNC="$(stat -f '%Sm' -t '%Y-%m-%d %H:%M' "$TURSO_STAMP" 2>/dev/null || stat -c '%y' "$TURSO_STAMP" 2>/dev/null | cut -d. -f1)"
      CTX+="
⚠️ Turso sync last succeeded $LAST_SYNC on this machine and the most recent attempt did NOT succeed: [$TURSO_LAST_LINE] — check ~/.claude/.turso-last-sync.log. The async sync hook retries each session, but it keeps failing.
"
      ;;
  esac
fi

# Neglected custom commands nudge — at most once per 7 days, only if any
# user-installed slash command has gone unused for 30+ days.
NUDGE_STAMP="$HOME/.claude/state/commands-nudge.touch"
NUDGE_FRESH="$(find "$NUDGE_STAMP" -mmin -10080 2>/dev/null)"
if [ -z "$NUDGE_FRESH" ] && [ -d "$HOME/.claude/commands" ]; then
  CUTOFF="$(date -v-30d '+%Y-%m-%d %H:%M:%S' 2>/dev/null || date -d '30 days ago' '+%Y-%m-%d %H:%M:%S')"
  NEGLECTED=""
  for cmd_file in "$HOME/.claude/commands/"*.md; do
    [ -f "$cmd_file" ] || continue
    cmd="$(basename "$cmd_file" .md)"
    case "$cmd" in *.bak.*) continue ;; esac
    last="$(sqlite3 "$HOME/.claude/prompt-history.db" \
      "SELECT MAX(timestamp) FROM prompts WHERE prompt = '/$cmd' OR prompt LIKE '/$cmd %' OR prompt LIKE '/$cmd' || x'0a' || '%';" 2>/dev/null)"
    if [ -z "$last" ] || [ "$last" \< "$CUTOFF" ]; then
      desc="$(awk -F': *' '/^description:/{sub(/^[ \t]+/, "", $2); print $2; exit}' "$cmd_file")"
      [ -z "$desc" ] && desc="(no description)"
      if [ -z "$last" ]; then
        NEGLECTED+="   /$cmd — $desc (never used)
"
      else
        NEGLECTED+="   /$cmd — $desc (last used $last)
"
      fi
    fi
  done
  if [ -n "$NEGLECTED" ]; then
    CTX+="
Custom commands you haven't used in 30+ days (weekly reminder):
$NEGLECTED"
    mkdir -p "$(dirname "$NUDGE_STAMP")"
    touch "$NUDGE_STAMP"
  fi
fi

printf '%s' "$CTX"
