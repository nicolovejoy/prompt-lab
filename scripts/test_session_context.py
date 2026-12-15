"""
scripts/test_session_context.py — verify session-context.sh and
session-start.sh agree, and that session-context.sh's own guard clauses work.
Hermetic: every run uses a throwaway HOME and fixture checkouts under it, so it
needs no particular repo location and never touches the real ~/.claude.

Standalone runner (this repo doesn't use pytest — see CLAUDE.md Testing section).
"""
import datetime
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

REPO_DIR = subprocess.run(
    ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True
).stdout.strip()

failures = []

# Hermetic by construction: every run below gets a throwaway HOME (the script
# reads only $HOME, plus HANDOFF_* overrides), and the cwd is a fixture git
# checkout under $HOME/src. Nothing touches the real ~/.claude (no history DB,
# no nudge stamp) and the test does not care where the repo is checked out, so
# it runs in CI. Inherited HANDOFF_*/GIT_* variables are scrubbed so a developer
# shell cannot change the outcome.
_TMP = tempfile.TemporaryDirectory()
ROOT = pathlib.Path(_TMP.name).resolve()
HOME_DIR = ROOT / "home"
PROJECT = "fixture-proj"
CHECKOUT = HOME_DIR / "src" / PROJECT
CHECKOUT.mkdir(parents=True)


def hermetic_env(home=None, **extra):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("HANDOFF_", "GIT_"))}
    env["HOME"] = str(home or HOME_DIR)
    # No system or global git config either: gpgsign, hooksPath, safe.directory.
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env.update(extra)
    return env


_GIT_ID = ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid"]
subprocess.run(["git", "init", "-q"], cwd=CHECKOUT, check=True, capture_output=True, env=hermetic_env())
(CHECKOUT / "a.txt").write_text("a\n")
subprocess.run(["git", "add", "a.txt"], cwd=CHECKOUT, check=True, capture_output=True, env=hermetic_env())
subprocess.run(["git", *_GIT_ID, "commit", "-q", "-m", "fixture first commit"],
               cwd=CHECKOUT, check=True, capture_output=True, env=hermetic_env())
(CHECKOUT / "dirty.txt").write_text("x\n")  # an untracked file for "Uncommitted:"


# The "neglected custom commands" nudge in session-context.sh is
# self-extinguishing: if the nudge stamp is >7 days stale and a command
# qualifies, whichever of the two invocations below runs first emits the
# nudge text AND touches the stamp, so the second invocation won't see it,
# making the two outputs differ. The fixture HOME has no ~/.claude/commands, so
# the nudge cannot fire in sections 1-5; section 7 covers the nudge itself.
NUDGE_STAMP = HOME_DIR / ".claude" / "state" / "commands-nudge.touch"
NUDGE_STAMP.parent.mkdir(parents=True, exist_ok=True)
NUDGE_STAMP.touch(exist_ok=True)


def check(name, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {name}" + (f" — {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(name)


# 1. session-context.sh run standalone from the repo root produces non-empty
#    output containing the expected field labels.
CTX_SH = f"{REPO_DIR}/workflow/bin/session-context.sh"
HOOK_SH = f"{REPO_DIR}/workflow/hooks/session-start.sh"
ctx_result = subprocess.run(
    [CTX_SH], cwd=CHECKOUT, capture_output=True, text=True, env=hermetic_env()
)
check("session-context.sh exits 0", ctx_result.returncode == 0)
ctx_out = ctx_result.stdout
check("session-context.sh output non-empty", len(ctx_out.strip()) > 0)
for label in ("Today:", "Machine:", f"Project: {PROJECT}", f"Working dir: {CHECKOUT}",
              "Recent commits:\n", "fixture first commit", "Uncommitted:\n", "dirty.txt"):
    check(f"session-context.sh output contains '{label}'", label in ctx_out)

# 2. session-start.sh's JSON output wraps EXACTLY session-context.sh's stdout
#    plus the readup nudge sentence — i.e. the hook is a thin wrapper, not a
#    second copy of the gathering logic.
hook_result = subprocess.run(
    [HOOK_SH],
    cwd=CHECKOUT,
    input="{}",
    capture_output=True,
    text=True,
    env=hermetic_env(),
)
check("session-start.sh exits 0", hook_result.returncode == 0)
try:
    hook_json = json.loads(hook_result.stdout)
    additional_context = hook_json["hookSpecificOutput"]["additionalContext"]
    check("session-start.sh output is valid JSON with additionalContext", True)
except (json.JSONDecodeError, KeyError) as e:
    check("session-start.sh output is valid JSON with additionalContext", False, str(e))
    additional_context = ""

expected_suffix = (
    "The user has NOT run /readup yet — they may or may not. Do not "
    "preemptively summarize. Use this context to answer their first "
    "message in an informed way."
)
check(
    "hook's additionalContext starts with session-context.sh's stdout",
    additional_context.startswith(ctx_out),
)
check(
    "hook's additionalContext ends with the readup nudge sentence",
    additional_context.rstrip().endswith(expected_suffix),
)

# 3. Guard clause: outside ~/src/*, session-context.sh prints nothing.
outside_result = subprocess.run(
    [CTX_SH], cwd=ROOT, capture_output=True, text=True, env=hermetic_env()
)
check("session-context.sh silent outside ~/src/*", outside_result.stdout == "")

# 4. Guard clause at hook level: when session-context.sh produces empty output
#    (guard fails), session-start.sh exits 0 with zero stdout (no JSON) to
#    preserve the exact old behavior when the guard fails.
hook_outside_result = subprocess.run(
    [HOOK_SH], input="{}", cwd=ROOT, capture_output=True, text=True, env=hermetic_env()
)
check("session-start.sh produces zero stdout outside ~/src/*", hook_outside_result.stdout == "")
check("session-start.sh exits 0 outside ~/src/*", hook_outside_result.returncode == 0)

# 5. Handoff channel injection is headline-only and age-capped. Build a fake
#    ~/src/.handoff with one channel matching this repo's basename and three
#    entries: fresh, stale, and fresh-with-a-multiline-body. Bodies must never
#    reach the output (they were 99% of a 194 KB injection on 2026-09-13).
project = PROJECT
fresh = (datetime.date.today() - datetime.timedelta(days=3)).isoformat()
stale = (datetime.date.today() - datetime.timedelta(days=90)).isoformat()
with tempfile.TemporaryDirectory() as td:
    hd = pathlib.Path(td) / ".handoff"
    (hd / ".git").mkdir(parents=True)
    channel = hd / f"peer-{project}.md"
    channel.write_text(
        "---\n"
        f"repos: [peer, {project}]\n"
        "---\n"
        "## Active\n\n"
        f"### {fresh} peer → {project}: FRESH_HEADLINE_ONE\n\n"
        "BODY_LINE_MUST_NOT_APPEAR_ONE\n\n"
        f"### {stale} peer → {project}: STALE_HEADLINE\n\n"
        "BODY_LINE_MUST_NOT_APPEAR_TWO\n\n"
        f"### {fresh} {project} → peer: FRESH_HEADLINE_TWO\n\n"
        "BODY_LINE_MUST_NOT_APPEAR_THREE\nsecond body line\n\n"
        "## Archived\n\n"
        f"### {fresh} peer → {project}: ARCHIVED_HEADLINE\n"
    )
    env = hermetic_env(HANDOFF_DIR=str(hd), HANDOFF_BIN="/nonexistent/handoff.sh")
    r = subprocess.run(
        [CTX_SH], cwd=CHECKOUT, capture_output=True, text=True, env=env
    )
    out = r.stdout
    check("handoff: script exits 0 with fake channel", r.returncode == 0, r.stderr[-300:])
    check("handoff: fresh headline one listed", "FRESH_HEADLINE_ONE" in out)
    check("handoff: this repo's own outgoing headline NOT listed", "FRESH_HEADLINE_TWO" not in out)
    check("handoff: stale headline NOT listed", "STALE_HEADLINE" not in out)
    check("handoff: archived headline NOT listed", "ARCHIVED_HEADLINE" not in out)
    check("handoff: no body text leaks", "BODY_LINE_MUST_NOT_APPEAR" not in out and "second body line" not in out)
    check("handoff: counts in header",
          f"peer-{project}.md: 3 active entries, 2 newer than 30d, 1 incoming" in out)
    check("handoff: says how to read a channel, once",
          out.count("~/src/.handoff/<channel>.md") == 1 and "## Active" in out)

    # Window is overridable (so a repo can widen it) — with 100 days the stale one shows.
    env2 = dict(env, HANDOFF_HEADLINE_DAYS="100")
    out2 = subprocess.run(
        [CTX_SH], cwd=CHECKOUT, capture_output=True, text=True, env=env2
    ).stdout
    check("handoff: HANDOFF_HEADLINE_DAYS widens the window", "STALE_HEADLINE" in out2)
    check("handoff: widened header counts", "3 active entries, 3 newer than 100d" in out2)

    # Non-numeric window falls back to the 30d default rather than admitting
    # every entry ever written (empty cutoff from a failed `date` call).
    env_bad = dict(env, HANDOFF_HEADLINE_DAYS="abc")
    out_bad = subprocess.run(
        [CTX_SH], cwd=CHECKOUT, capture_output=True, text=True, env=env_bad
    ).stdout
    check("handoff: non-numeric HANDOFF_HEADLINE_DAYS falls back to 30d", "newer than 30d" in out_bad)

    # Stale count: Active entries older than HANDOFF_STALE_DAYS are counted in
    # the channel's header, in both directions, and one line says how to close
    # them. Never a headline, never a body, and nothing from Archived.
    check("stale: the 90-day-old entry is counted in the header",
          "1 incoming, 1 older than 14d" in out, out[-900:])
    check("stale: one line says how to close", out.count("handoff.sh archive") == 1)
    out_s = subprocess.run([CTX_SH], cwd=CHECKOUT, capture_output=True, text=True,
                           env=dict(env, HANDOFF_STALE_DAYS="2")).stdout
    check("stale: HANDOFF_STALE_DAYS narrows it, own outgoing notes included",
          "3 older than 2d" in out_s, out_s[-900:])
    out_s = subprocess.run([CTX_SH], cwd=CHECKOUT, capture_output=True, text=True,
                           env=dict(env, HANDOFF_STALE_DAYS="200")).stdout
    check("stale: nothing old enough, no count and no how-to line",
          "older than 200d" not in out_s and "handoff.sh archive" not in out_s, out_s[-900:])
    out_s = subprocess.run([CTX_SH], cwd=CHECKOUT, capture_output=True, text=True,
                           env=dict(env, HANDOFF_STALE_DAYS="abc")).stdout
    check("stale: non-numeric HANDOFF_STALE_DAYS falls back to 14d",
          "1 older than 14d" in out_s)
    # An undated `### ` line is not graded: it must not read as old.
    channel.write_text(channel.read_text().replace(
        "## Active\n\n", "## Active\n\n### undated heading inside Active\n\n", 1))
    out_s = subprocess.run([CTX_SH], cwd=CHECKOUT, capture_output=True, text=True, env=env).stdout
    check("stale: an undated headline is not counted as old",
          "4 active entries" in out_s and "1 older than 14d" in out_s, out_s[-900:])
    channel.write_text(channel.read_text().replace("### undated heading inside Active\n\n", "", 1))

    # Headers inside a code fence are body text: an entry that quotes an old
    # `### <date>` line, or a `## ` line, must not change any count.
    original = channel.read_text()
    channel.write_text(original.replace(
        "BODY_LINE_MUST_NOT_APPEAR_ONE\n",
        f"BODY_LINE_MUST_NOT_APPEAR_ONE\n\n```\n## quoted section\n### {stale} quoted → {project}: FENCED_HEADLINE\n```\n", 1))
    out_s = subprocess.run([CTX_SH], cwd=CHECKOUT, capture_output=True, text=True, env=env).stdout
    check("fence: a quoted headline is not an entry, and entries after it still count",
          "3 active entries, 2 newer than 30d, 1 incoming, 1 older than 14d" in out_s
          and "FENCED_HEADLINE" not in out_s, out_s[-900:])
    # A fence that is never closed: the channel is named as unreadable, never
    # dropped and never counted.
    channel.write_text(original.replace(
        "BODY_LINE_MUST_NOT_APPEAR_ONE\n", "BODY_LINE_MUST_NOT_APPEAR_ONE\n\n```\nnever closed\n", 1))
    out_s = subprocess.run([CTX_SH], cwd=CHECKOUT, capture_output=True, text=True, env=env).stdout
    check("unclosed fence: channel reported as could-not-read, not silent",
          "Could not read" in out_s and f"peer-{project}" in out_s and "active entries" not in out_s,
          out_s[-900:])
    channel.write_text(original)

    # M == 0: a channel with only stale entries still prints its header (with
    # count) so an old-but-unarchived backlog stays visible — just no headlines.
    env3 = dict(env, HANDOFF_HEADLINE_DAYS="1")
    out3 = subprocess.run(
        [CTX_SH], cwd=CHECKOUT, capture_output=True, text=True, env=env3
    ).stdout
    check("handoff: M==0 channel is still counted, and not called empty",
          f"in: peer-{project} (3 active, 0 newer than 1d, 1 older than 14d)" in out3
          and "older active entries are counted, not read" in out3 and "No open asks" not in out3)
    check(
        "handoff: M==0 no headlines listed",
        "FRESH_HEADLINE_ONE" not in out3 and "FRESH_HEADLINE_TWO" not in out3 and "STALE_HEADLINE" not in out3,
    )

# 5b. The cap: only fresh headlines that still ask something of this repo, the
#     newest HANDOFF_HEADLINE_MAX of them. Whatever is not printed must still be
#     counted, or a hidden entry would read as "nothing waiting".
with tempfile.TemporaryDirectory() as td:
    hd = pathlib.Path(td) / ".handoff"
    (hd / ".git").mkdir(parents=True)

    def day(n):
        return (datetime.date.today() - datetime.timedelta(days=n)).isoformat()

    (hd / f"peer-{project}.md").write_text(
        "---\n"
        f"repos: [peer, {project}]\n"
        "---\n"
        "## Active\n\n"
        f"### {day(9)} peer → {project}: ASK_OLDEST\n\n"
        f"### {day(2)} peer → {project}: ASK_NEWEST\n\n"
        f"### {day(5)} peer → {project}: ASK_MIDDLE\n\n"
        f"### {day(7)} peer → {project}: ASK_THIRD\n\n"
        f"### {day(1)} peer → {project}: DONE_ONE, nothing needed\n\n"
        f"### {day(1)} peer → {project}: token not RECEIVED_IS_AN_ASK received\n\n"
        f"### {day(1)} peer → {project}: DONE_THREE; no reply needed\n\n"
        f"### {day(1)} {project} → peer: OUTGOING\n\n"
        f"### {day(1)} peer → other, {project}: ASK_TWO_TARGETS\n\n"
        f"### {day(1)} peer → garm/{project}: SLASH_RECIPIENT\n\n"
        f"### {day(1)} peer → all: ALL_RECIPIENT\n\n"
        f"### {day(1)} {project} (laptop) → peer: ODD_SENDER\n\n"
        "## Archived\n"
    )
    (hd / f"quiet-{project}.md").write_text(
        "---\n"
        f"repos: [quiet, {project}]\n"
        "---\n"
        "## Active\n\n"
        f"### {day(1)} {project} → quiet: OUTGOING_ONLY\n\n"
        "## Archived\n"
    )
    (hd / f"odd-{project}.md").write_text(
        "---\n"
        f"repos: [odd, {project}]\n"
        "---\n"
        "## Active\n\n"
        f"### {day(1)} NO_ARROW_HEADLINE\n\n"
        "## Archived\n"
    )
    env = hermetic_env(HANDOFF_DIR=str(hd), HANDOFF_BIN="/nonexistent/handoff.sh")
    out = subprocess.run([CTX_SH], cwd=CHECKOUT, capture_output=True, text=True, env=env).stdout
    wide = subprocess.run([CTX_SH], cwd=CHECKOUT, capture_output=True, text=True,
                          env=dict(env, HANDOFF_HEADLINE_MAX="20")).stdout
    for kept in ("ASK_OLDEST", "ASK_NEWEST", "ASK_MIDDLE", "ASK_THIRD", "ASK_TWO_TARGETS",
                 "RECEIVED_IS_AN_ASK", "SLASH_RECIPIENT", "ALL_RECIPIENT", "ODD_SENDER"):
        check(f"cap: {kept} is kept", kept in wide, wide)
    check("cap: only sure drops are dropped",
          "DONE_ONE" not in wide and "DONE_THREE" not in wide and "OUTGOING" not in wide)
    check("cap: at most three per channel by default",
          sum(1 for line in out.splitlines() if line.startswith("### ") and "peer →" in line or "(laptop)" in line) == 3, out)
    check("cap: newest first, oldest left out",
          "ASK_OLDEST" not in out and "ASK_THIRD" not in out and "ASK_MIDDLE" not in out)
    check("cap: unlisted entries are still counted",
          f"peer-{project}.md: 12 active entries, 12 newer than 30d, 9 incoming" in out, out)
    check("cap: a channel with nothing incoming is named with its count",
          f"quiet-{project} (1 active, 1 newer than 30d)" in out, out)
    check("cap: a headline with no arrow is shown, not dropped", "NO_ARROW_HEADLINE" in out)
    one = subprocess.run([CTX_SH], cwd=CHECKOUT, capture_output=True, text=True,
                         env=dict(env, HANDOFF_HEADLINE_MAX="1")).stdout
    check("cap: HANDOFF_HEADLINE_MAX narrows it",
          sum(1 for line in one.splitlines() if line.startswith("### ") and "NO_ARROW" not in line) == 1, one)
    bad = subprocess.run([CTX_SH], cwd=CHECKOUT, capture_output=True, text=True,
                         env=dict(env, HANDOFF_HEADLINE_MAX="x")).stdout
    check("cap: non-numeric HANDOFF_HEADLINE_MAX falls back to 3",
          sum(1 for line in bad.splitlines() if line.startswith("### ") and "NO_ARROW" not in line) == 3, bad)

# 6. A Fossil checkout under ~/src gets start context too. It used to get none:
#    "not a git repo" was read as "not a project" (ear-worm, 2026-11-20). Runs
#    against a fake `fossil` and a temp HOME, so CI needs no Fossil.
with tempfile.TemporaryDirectory() as td:
    home = pathlib.Path(td).resolve() / "home"
    checkout = home / "src" / "ear-worm"
    checkout.mkdir(parents=True)
    (checkout / ".fslckout").write_text("")
    plain = home / "src" / "just-a-folder"
    plain.mkdir()
    fakebin = home / "fakebin"
    fakebin.mkdir()
    fossil = fakebin / "fossil"
    fossil.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  timeline) printf '4ac5718d63 add the lyric view\\n14787350f3 initial empty check-in\\n"
        "+++ no more data (2) +++\\n' ;;\n"
        "  changes) printf 'EDITED     Sources/App.swift\\nEXTRA      .hidden\\n' ;;\n"
        "esac\n"
    )
    fossil.chmod(0o755)
    script = f"{REPO_DIR}/workflow/bin/session-context.sh"
    env = hermetic_env(home, PATH=f"{fakebin}:{os.environ['PATH']}",
                       HANDOFF_DIR=str(home / "no-handoff"))

    r = subprocess.run([script], cwd=checkout, capture_output=True, text=True, env=env)
    out = r.stdout
    check("fossil: script exits 0", r.returncode == 0, r.stderr[-300:])
    check("fossil: checkout gets context", "Project: ear-worm" in out, out[:300])
    check("fossil: context says the checkout is Fossil", "Checkout: Fossil, not git." in out)
    check("fossil: recent commits listed", "4ac5718d63 add the lyric view" in out)
    check("fossil: timeline trailer is not a commit", "no more data" not in out)
    check("fossil: uncommitted and untracked files listed",
          "Uncommitted:\nEDITED     Sources/App.swift\nEXTRA      .hidden" in out)

    # A fossil that fails (a moved repository file, an older version) is not
    # "no commits, clean tree".
    fossil.write_text("#!/bin/sh\necho 'repository does not exist' >&2\nexit 1\n")
    r = subprocess.run([script], cwd=checkout, capture_output=True, text=True, env=env)
    check("fossil failing: says commits and files were NOT read",
          "A fossil command failed" in r.stdout and "were NOT read" in r.stdout
          and "Recent commits:" not in r.stdout and "Uncommitted:" not in r.stdout,
          r.stdout[:400])

    # session-context.sh copied alone: it cannot tell a Fossil checkout from a
    # plain folder, and must say so rather than print nothing.
    lone = home / "lonebin"
    lone.mkdir()
    shutil.copy(script, lone / "session-context.sh")
    r = subprocess.run([str(lone / "session-context.sh")], cwd=checkout,
                       capture_output=True, text=True, env=env)
    check("helper missing: says context was not produced",
          "not produced" in r.stdout and "_gc_project.sh" in r.stdout, r.stdout[:300])

    silent = subprocess.run([script], cwd=plain, capture_output=True, text=True, env=env)
    check("a plain folder under ~/src still gets nothing", silent.stdout == "")

    # A repository git cannot read (exit 128 under a .git entry) is a project.
    # It used to get no context at all, like a plain folder.
    damaged = home / "src" / "damaged"
    (damaged / "sub").mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=damaged, check=True, capture_output=True, env=env)
    (damaged / ".git" / "HEAD").unlink()
    r = subprocess.run([script], cwd=damaged / "sub", capture_output=True, text=True, env=env)
    check("damaged repo: says context was not produced, and why",
          "not produced" in r.stdout and "git could not read this checkout (exit 128)" in r.stdout
          and "were NOT read" in r.stdout, r.stdout[:400])
    check("damaged repo: no commits or clean tree are claimed",
          "Recent commits:" not in r.stdout and "Uncommitted:" not in r.stdout, r.stdout[:400])

    # A git that fails any other way (the Xcode license prompt) says so as well.
    gitbin = home / "brokengit"
    gitbin.mkdir()
    (gitbin / "git").write_text("#!/bin/sh\necho 'xcode license not accepted' >&2\nexit 69\n")
    (gitbin / "git").chmod(0o755)
    r = subprocess.run([script], cwd=plain, capture_output=True, text=True,
                       env=dict(env, PATH=f"{gitbin}:{env['PATH']}"))
    check("broken git: says context was not produced, with git's message",
          "not produced" in r.stdout and "(exit 69): xcode license not accepted" in r.stdout,
          r.stdout[:400])

    bare = "/usr/bin:/bin"
    if shutil.which("fossil", path=bare):
        print("[SKIP] missing-fossil case: /usr/bin:/bin holds a fossil here")
    else:
        r = subprocess.run([script], cwd=checkout, capture_output=True, text=True,
                           env=dict(env, PATH=bare))
        check("fossil missing: says commits and files were NOT read",
              "were NOT read" in r.stdout and "Recent commits:" not in r.stdout, r.stdout[:400])

# 7. The weekly nudge for neglected custom commands, in a throwaway HOME: it
#    fires once for a command with no history, touches its stamp, and then stays
#    quiet. Exercises the GNU `date -d` fallback on Linux.
with tempfile.TemporaryDirectory() as td:
    home = pathlib.Path(td).resolve() / "home"
    (home / "src" / PROJECT).mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=home / "src" / PROJECT, check=True,
                   capture_output=True, env=hermetic_env(home))
    cmds = home / ".claude" / "commands"
    cmds.mkdir(parents=True)
    (cmds / "oldcmd.md").write_text("---\ndescription: An unused fixture command\n---\nbody\n")
    stamp = home / ".claude" / "state" / "commands-nudge.touch"
    env = hermetic_env(home)
    cwd = home / "src" / PROJECT
    r = subprocess.run([CTX_SH], cwd=cwd, capture_output=True, text=True, env=env)
    check("nudge: fires for a command with no history",
          "/oldcmd \u2014 An unused fixture command (never used)" in r.stdout, r.stdout[-300:])
    check("nudge: touches its stamp in the fixture HOME", stamp.exists())
    r = subprocess.run([CTX_SH], cwd=cwd, capture_output=True, text=True, env=env)
    check("nudge: quiet while the stamp is fresh", "oldcmd" not in r.stdout, r.stdout[-300:])

# 8. Last session follows project aliases: a renamed project's sessions are
#    filed under its old name, and the lookup must still find them. Without
#    the alias table, it falls back to the exact name.
import sqlite3  # noqa: E402

for with_aliases in (True, False):
    with tempfile.TemporaryDirectory() as td:
        home = pathlib.Path(td).resolve() / "home"
        cwd = home / "src" / "renamed-proj"
        cwd.mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=cwd, check=True,
                       capture_output=True, env=hermetic_env(home))
        (home / ".claude" / "state").mkdir(parents=True)
        (home / ".claude" / "state" / "commands-nudge.touch").touch()
        db = sqlite3.connect(home / ".claude" / "prompt-history.db")
        db.execute("CREATE TABLE sessions (project TEXT, summary TEXT, started_at TEXT, ended_at TEXT)")
        db.execute("INSERT INTO sessions VALUES ('old-name', 'OLD_NAME_SUMMARY', '2026-11-01 10:00', '2026-11-01 11:00')")
        db.execute("INSERT INTO sessions VALUES ('renamed-proj', 'EXACT_SUMMARY', '2026-10-01 10:00', '2026-10-01 11:00')")
        if with_aliases:
            db.execute("CREATE TABLE project_aliases (alias TEXT PRIMARY KEY, canonical TEXT NOT NULL)")
            db.execute("INSERT INTO project_aliases VALUES ('old-name', 'renamed-proj')")
        db.commit()
        db.close()
        r = subprocess.run([CTX_SH], cwd=cwd, capture_output=True, text=True, env=hermetic_env(home))
        if with_aliases:
            check("last session: newest row under an alias is found",
                  "Last session: OLD_NAME_SUMMARY" in r.stdout, r.stdout[:400])
        else:
            check("last session: no alias table falls back to the exact name",
                  "Last session: EXACT_SUMMARY" in r.stdout, r.stdout[:400])

_TMP.cleanup()

print()
if failures:
    print(f"{len(failures)} FAILURE(S): {failures}")
    sys.exit(1)
print("All checks passed.")
