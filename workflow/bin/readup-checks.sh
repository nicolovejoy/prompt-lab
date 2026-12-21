#!/bin/bash
# readup-checks.sh — readup's read-only probes in one call (2026-09-13).
# Prints KEY=VALUE lines / KEY: blocks; ALWAYS exits 0; never merges, checks out,
# or writes to the tree. It does fetch (for Fossil, `fossil pull`).
# /readup interprets the keys (see readup.md).
# Portable: must run on macOS (BSD) and Linux (GNU) userland.

RC_BIN_DIR="$(dirname "$(readlink -f "$0" 2>/dev/null || echo "$0")")"
if [ -f "$RC_BIN_DIR/_gc_project.sh" ]; then
  # shellcheck source=./_gc_project.sh
  . "$RC_BIN_DIR/_gc_project.sh"
  project="$(gc_resolve_project "$PWD")"
  # An older helper beside this script cannot tell an unreadable repository
  # from a plain directory. Say so; do not answer "not a git repo" in silence.
  command -v gc_git_entry_root >/dev/null 2>&1 || echo "PROJECT_RESOLVER=out-of-date"
else
  project="$(basename "$PWD")"
  echo "PROJECT_RESOLVER=fallback-basename"
fi
echo "PROJECT=$project"
in_repo=0; git_rc=0
git_err="$(git rev-parse --is-inside-work-tree 2>&1 >/dev/null)" || git_rc=$?
[ "$git_rc" -eq 0 ] && in_repo=1
# git answers 128 for "not a repository" and for one it cannot read (a damaged
# .git, a pruned worktree record). With a .git entry here or above, or any other
# failure, the checkout is unreadable: that is not "not a git repo".
unreadable=0; skip_reason=not-a-git-repo
if [ "$in_repo" != 1 ] && command -v git >/dev/null 2>&1; then
  if [ "$git_rc" -ne 128 ]; then
    unreadable=1
  elif command -v gc_git_entry_root >/dev/null 2>&1 && gc_git_entry_root "$PWD" >/dev/null; then
    unreadable=1
  fi
  [ "$unreadable" = 1 ] && skip_reason=repo-unreadable
fi
# A Fossil checkout (ear-worm, 2026-11-20) is a project too, just not a git one.
fossil_root=""
if [ "$in_repo" != 1 ] && [ "$unreadable" != 1 ] && command -v gc_fossil_root >/dev/null 2>&1; then
  fossil_root="$(gc_fossil_root "$PWD")" || fossil_root=""
fi

# `fossil pull` is Fossil's `git fetch`: it fills the repository file and leaves
# the working files alone. Its exit status proves nothing: 2.28 exits 0 and
# prints "Pull done" when it could not connect or was refused, and `fossil sql`
# exits 0 on an SQL error. So a pull counts only with a completed round trip and
# no line this does not know, and every value below is checked before it prints.
fossil_error() {  # $1 = reason; a URL in it may carry a password
  echo "REMOTE=fossil-error"
  printf '%s\n' "$1" | sed -E 's#://[^/@ ]*@#://#g' | grep . | head -3 | sed 's/^/  /'
}
fossil_remote() {
  local out rc odd here branch counts behind unsent leaves counts_re='^1 [0-9]+ [0-9]+$'
  command -v fossil >/dev/null 2>&1 || { fossil_error "the fossil command is not installed"; return; }
  out="$(fossil remote </dev/null 2>&1)" || { fossil_error "fossil remote: $out"; return; }
  [ "$out" = off ] && { echo "REMOTE=fossil-no-remote"; return; }
  # stdin is closed so a missing password fails instead of prompting.
  out="$(fossil pull </dev/null 2>&1)"; rc=$?
  out="$(printf '%s\n' "$out" | tr '\r' '\n')"
  odd="$(printf '%s\n' "$out" | grep -Ev '^(Pull from .*|Round-trips: [0-9]+ .*| *Pull done, .*|[[:space:]]*)$')"
  if [ "$rc" -ne 0 ] || [ -n "$odd" ] || ! printf '%s\n' "$out" | grep -Eq '^Round-trips: [1-9]'; then
    fossil_error "${odd:-fossil pull exit $rc, no completed round trip}"; return
  fi
  here="$(fossil info 2>/dev/null | awk '$1 == "checkout:" {print $2}')"
  printf '%s\n' "$here" | grep -Eq '^[0-9a-f]{40,64}$' || { fossil_error "could not read the current check-in"; return; }
  branch="$(fossil branch current 2>/dev/null)"
  # Behind = descendants of this check-in on its own branch (tag 8 is Fossil's
  # `branch`; `fossil update` brings in no other), from the parent-link table (`timeline
  # descendants` was seen to print none with a newer child present). Unsent =
  # artifacts no remote has had yet (check-ins, tickets, wiki edits). `info`
  # prints 40 characters of a 64-character hash, hence the prefix match; the
  # leading 1 proves it found exactly one check-in.
  counts="$(fossil sql --readonly "with recursive d(rid) as (select rid from blob where uuid glob '$here*' union select cid from plink join d on pid = d.rid) select (select count(*) from blob where uuid glob '$here*') || ' ' || ((select count(*) from d join tagxref t on t.rid = d.rid where t.tagid = 8 and t.tagtype > 0 and t.value = (select value from tagxref where tagid = 8 and tagtype > 0 and rid = (select rid from blob where uuid glob '$here*'))) - 1) || ' ' || (select count(*) from unsent)" </dev/null 2>&1 | tr -d "'")"
  [[ $counts =~ $counts_re ]] || { fossil_error "could not count check-ins: $counts"; return; }
  read -r _ behind unsent <<< "$counts"
  leaves="$(fossil leaves -W 0 2>&1 | grep -E '^ *\([0-9]+\) .*\[[0-9a-f]{10,}\]')"
  [ -n "$leaves" ] || { fossil_error "could not read the open leaves"; return; }
  echo "REMOTE=fossil branch=${branch:-unknown} behind=$behind unsent=$unsent"
  # Open leaves other than this check-in: newer work, a fork, or another branch.
  # Match the line's own hash only: a side branch's line ends "(branched from:
  # [<this check-in>])" and must stay.
  leaves="$(printf '%s\n' "$leaves" | grep -Ev "^ *\([0-9]+\) [0-9: -]+ \[$(printf '%.10s' "$here")")"
  if [ -n "$leaves" ]; then echo "LEAVES:"; printf '%s\n' "$leaves" | head -10 | cut -c1-200; fi
}

# --- 2. remote check (fetch only) ------------------------------------------------
if [ "$in_repo" = 1 ]; then
  cd "$(git rev-parse --show-toplevel 2>/dev/null || echo .)"
  # origin alone when there is one: --all fails on any dead extra remote (a
  # deleted *-codex clone, songpath 2026-10-17) and then origin reads as
  # unchecked too.
  # The other remotes are fetched one by one after it, and any that fails is
  # named on REMOTE_EXTRA rather than hidden.
  extra_dead=""
  if git remote 2>/dev/null | grep -qx origin; then
    fetch_out="$(git fetch --quiet --prune origin 2>&1)"; fetch_rc=$?
    if [ "$fetch_rc" -eq 0 ]; then
      for r in $(git remote 2>/dev/null | grep -vx origin); do
        git fetch --quiet --prune "$r" >/dev/null 2>&1 || extra_dead="$extra_dead $r"
      done
    fi
  else
    fetch_out="$(git fetch --quiet --all --prune 2>&1)"; fetch_rc=$?
  fi
  if [ "$fetch_rc" -eq 0 ]; then
    echo "REMOTE=$(git status -sb 2>/dev/null | head -1)"
    echo "TRACKING:"
    git for-each-ref --format='%(refname:short) %(upstream:short) %(upstream:track)' refs/heads | awk '$3 != "" {print "  " $0}'
    echo "REMOTE_ONLY:"
    git branch -r --no-merged 2>/dev/null | grep -v HEAD | sed 's/^/  /'
    [ -n "$extra_dead" ] && echo "REMOTE_EXTRA=unreachable:$extra_dead (their REMOTE_ONLY branches may be stale)"
  else
    echo "REMOTE=error"
    printf '%s\n' "$fetch_out" | head -3 | sed 's/^/  fetch: /'
    echo "TRACKING=unavailable (fetch failed; local tracking data may be stale)"
    echo "REMOTE_ONLY=unavailable (fetch failed)"
  fi
  # --- 4. other agents --------------------------------------------------------
  wt="$(git worktree list 2>/dev/null)"
  if [ "$(printf '%s\n' "$wt" | wc -l | tr -d ' ')" -gt 1 ]; then
    echo "WORKTREES:"; printf '%s\n' "$wt" | sed 's/^/  /'
  else
    echo "WORKTREES=main-only"
  fi
elif [ "$unreadable" = 1 ]; then
  echo "REMOTE=unreadable"
  printf '%s\n' "git exit $git_rc: $git_err" | head -1 | sed 's/^/  /'
  echo "WORKTREES=unavailable (git could not read this checkout)"
elif [ -n "$fossil_root" ]; then
  cd "$fossil_root" || true
  fossil_remote; echo "WORKTREES=main-only"
else
  echo "REMOTE=not-a-git-repo"; echo "WORKTREES=main-only"
fi

# --- 5. resync marker --------------------------------------------------------
marker="$HOME/.claude/state/resync-$project.touch"
if [ -f "$marker" ] && [ "$in_repo" = 1 ]; then
  # GNU form first: see claude-md-size.sh for why the other order breaks on Linux.
  mt="$(stat -c %Y "$marker" 2>/dev/null || stat -f %m "$marker" 2>/dev/null || echo 0)"
  age_h=$(( ($(date +%s) - mt) / 3600 ))
  commits_since="$(git log --oneline --since="@$mt" 2>/dev/null | wc -l | tr -d ' ')"
else
  age_h=9999; commits_since=9999
fi
due=no; [ "$age_h" -ge 48 ] && [ "$commits_since" -gt 3 ] && due=yes
if [ "$in_repo" = 1 ]; then
  echo "RESYNC=age_h=$age_h commits_since=$commits_since due=$due"
else
  # /resync reads git history and GitHub issues. Outside a git repo the 9999s
  # above would read as "due" at every session start of a Fossil checkout.
  echo "RESYNC=skip reason=$skip_reason due=no"
fi

# --- 6. shared-conventions drift (check only) --------------------------------
conv() {  # $1 = file → in sync | behind | tampered | missing | absent | opted-out | unknown
  local f="$1" out
  if [ -x "$HOME/.claude/bin/sync-shared-md.sh" ]; then
    out="$("$HOME/.claude/bin/sync-shared-md.sh" --check "./$f" 2>&1 | head -1)"
    out="${out%%:*}"
    printf '%s' "${out:-unknown}"
  else
    printf 'skip'
  fi
}
# Some repos keep project instructions at .claude/CLAUDE.md instead of the root.
claude_md=CLAUDE.md
[ ! -f CLAUDE.md ] && [ -f .claude/CLAUDE.md ] && claude_md=.claude/CLAUDE.md
echo "CONVENTIONS_CLAUDE=$(conv "$claude_md")"

# --- 6b. CLAUDE.md size (reminder only; nothing here edits the file) ----------
if [ -x "$RC_BIN_DIR/claude-md-size.sh" ]; then
  echo "CLAUDE_SIZE=$("$RC_BIN_DIR/claude-md-size.sh" "$claude_md")"
else
  echo "CLAUDE_SIZE=skip"
fi

# --- 7. flush handoff channel -------------------------------------------------
if [ -d "$HOME/src/.handoff/.git" ] && [ -x "$HOME/.claude/bin/handoff.sh" ]; then
  "$HOME/.claude/bin/handoff.sh" sync >/dev/null 2>&1
  # $? must be read on the very next line — do not insert anything between.
  case $? in 0) echo "HANDOFF_SYNC=ok" ;; 3) echo "HANDOFF_SYNC=conflict" ;; 4) echo "HANDOFF_SYNC=offline" ;; *) echo "HANDOFF_SYNC=error" ;; esac
else
  echo "HANDOFF_SYNC=absent"
fi

# --- 8. CI health --------------------------------------------------------------
if [ "$in_repo" != 1 ]; then
  echo "CI_PROBE=skip reason=$skip_reason"
elif ! command -v gh >/dev/null 2>&1; then
  echo "CI_PROBE=skip reason=gh-not-installed"
elif ! gh auth status >/dev/null 2>&1; then
  echo "CI_PROBE=error"
  echo "  Could not verify GitHub authentication; check gh auth status."
else
  default_branch="$(git symbolic-ref refs/remotes/origin/HEAD 2>/dev/null | sed 's@^refs/remotes/origin/@@')"
  default_branch="${default_branch:-main}"
  ci_fields=status,conclusion,name,displayTitle,createdAt,headSha,url
  # Retry once: the session's first gh call can fail on a cold keychain lookup.
  ci_out="$(gh run list --branch "$default_branch" --limit 5 --json "$ci_fields" 2>&1)" \
    || ci_out="$(gh run list --branch "$default_branch" --limit 5 --json "$ci_fields" 2>&1)"
  if [ $? -ne 0 ]; then
    echo "CI_PROBE=error"; printf '%s\n' "$ci_out" | head -3 | sed 's/^/  /'
  else
    # A green default branch prints one line, not five runs of JSON (about
    # 1.4 KB of every readup, 2026-12-03). Green = the newest run succeeded.
    # A newest run that is still running is NOT green: the run behind it may
    # be red, and only the full block shows that. gh emits fields in
    # alphabetical order, so the newest run's conclusion sits before any free
    # text; anything this cannot read as green falls through to the full block.
    ci_first="${ci_out%%\}*}"
    case "$ci_first" in
      *'"conclusion":"success"'*) ci_green=1 ;;
      *) ci_green=0 ;;
    esac
    echo "CI_PROBE=ok"
    if [ "$ci_green" = 1 ]; then
      echo "CI_MAIN=green"
    else
      echo "CI_MAIN:"; printf '%s\n' "$ci_out" | sed 's/^/  /'
    fi
    if [ "$ci_out" = "[]" ] && ls .github/workflows/*.y*ml >/dev/null 2>&1; then
      echo "CI_PROBE_NOTE=workflow-files-exist-but-no-runs"
    fi
    current_branch="$(git branch --show-current)"
    if [ -n "$current_branch" ] && [ "$current_branch" != "$default_branch" ]; then
      echo "CI_BRANCH:"
      gh run list --branch "$current_branch" --limit 3 --json status,conclusion,name,displayTitle,createdAt,url 2>/dev/null | sed 's/^/  /'
    fi
  fi
fi

# --- 9. public-data drift (prompt-lab only) -----------------------------------
if [ "$project" = "prompt-lab" ] && [ -f scripts/check_public_allowlist.py ]; then
  py=python3; [ -x .venv/bin/python ] && py=.venv/bin/python
  pub_out="$("$py" scripts/check_public_allowlist.py 2>&1)"; rc=$?
  case $rc in
    0) echo "PUBLIC_DRIFT=ok" ;;
    10) echo "PUBLIC_DRIFT=drift" ;;
    2) echo "PUBLIC_DRIFT=config" ;;
    3) echo "PUBLIC_DRIFT=incomplete" ;;
    *) echo "PUBLIC_DRIFT=error" ;;
  esac
  [ $rc -ne 0 ] && printf '%s\n' "$pub_out" | sed 's/^/  /'
else
  echo "PUBLIC_DRIFT=skip"
fi
exit 0
