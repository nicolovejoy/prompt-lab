"""
scripts/test_handoff_archive.py — verify `handoff.sh archive`.

The verb moves one or more entries from `## Active` to the top of
`## Archived` with a one-line outcome, then commits and pushes like `append`.
It must refuse, and change nothing, unless every match names exactly one
Active entry.

Hermetic: a bare remote and two clones in a temp directory, a throwaway HOME,
no global git config. Never touches ~/src/.handoff.

Standalone runner (this repo doesn't use pytest — see CLAUDE.md Testing section).
"""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

REPO_DIR = subprocess.run(
    ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True
).stdout.strip()
HANDOFF_SH = f"{REPO_DIR}/workflow/bin/handoff.sh"
CHANNEL = "peer-fixture.md"

failures = []


def check(name, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {name}" + (f" — {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(name)


BASELINE = """---
repos: [peer, fixture]
---
# Handoff: peer <-> fixture

## Conventions

- When acting on an entry, move it under `## Archived`.

---

## Active

### 2026-03-03 peer → fixture: THIRD subject, merged

Third body.

### 2026-03-02 fixture → peer: SECOND subject, built

Second body, line one.

```
## not a section
### 2026-01-01 not an entry
```

Second body, after the fence.

### 2026-03-01 peer → fixture: FIRST subject

First body.

## Archived

### 2026-02-01 peer → fixture: OLD subject

Old body.

Resolved: old outcome.

## Appendix

Kept as is.
"""


class Sandbox:
    """A bare remote, a seeded baseline, and two working clones."""

    def __init__(self, baseline=BASELINE):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.remote = self.root / "remote.git"
        self.git(self.root, "init", "-q", "--bare", "-b", "main", str(self.remote))
        seed = self.clone("seed")
        (seed / CHANNEL).write_text(baseline)
        self.git(seed, "add", "-A")
        self.git(seed, "commit", "-q", "-m", "baseline")
        self.git(seed, "push", "-q", "origin", "HEAD:main")
        self.a = self.clone("a")
        self.b = self.clone("b")

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("HANDOFF_", "GIT_"))}
        env["HOME"] = str(self.home)
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env.update(extra)
        return env

    def git(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                              check=True, env=self.env())

    def clone(self, name):
        path = self.root / name
        self.git(self.root, "clone", "-q", str(self.remote), str(path))
        self.git(path, "config", "user.name", "Fixture")
        self.git(path, "config", "user.email", "fixture@example.invalid")
        self.git(path, "checkout", "-q", "-B", "main")
        self.git(path, "config", "branch.main.remote", "origin")
        self.git(path, "config", "branch.main.merge", "refs/heads/main")
        return path

    def run(self, clone, *args):
        return subprocess.run(["bash", HANDOFF_SH, *args], capture_output=True, text=True,
                              env=self.env(HANDOFF_REPO=str(clone)))

    def text(self, clone):
        return (clone / CHANNEL).read_text()

    def close(self):
        self._tmp.cleanup()


def sections(text):
    """Split a channel file into (active, archived, rest-after-archived)."""
    active = text.split("\n## Active\n", 1)[1].split("\n## Archived\n", 1)[0]
    after = text.split("\n## Archived\n", 1)[1]
    archived, _, rest = after.partition("\n## Appendix\n")
    return active, archived, rest


# 1. One entry: leaves Active, lands at the top of Archived with its body and
#    the outcome, and reaches the other clone.
sb = Sandbox()
r = sb.run(sb.a, "archive", CHANNEL, "FIRST subject", "Resolved: shipped on both sides.")
check("single: exits 0", r.returncode == 0, r.stderr[-300:])
active, archived, rest = sections(sb.text(sb.a))
check("single: gone from Active", "FIRST subject" not in active and "First body." not in active)
check("single: other entries stay in Active", "THIRD subject" in active and "SECOND subject" in active)
check("single: in Archived with body and outcome",
      "### 2026-03-01 peer → fixture: FIRST subject\n\nFirst body.\n\nResolved: shipped on both sides.\n" in archived,
      archived[:300])
check("single: lands above older archived entries",
      archived.index("FIRST subject") < archived.index("OLD subject"))
check("single: older archived entry untouched", "Old body.\n\nResolved: old outcome." in archived)
check("single: later section untouched", "Kept as is." in rest)
check("single: conventions untouched", "- When acting on an entry" in sb.text(sb.a))
check("single: says what it archived", "FIRST subject" in r.stdout, r.stdout)
check("single: no temp file left", not list(sb.a.glob("*.tmp.*")))
sb.git(sb.b, "pull", "-q", "--rebase")
check("single: pushed, the other clone sees it",
      "Resolved: shipped on both sides." in sb.text(sb.b))
check("single: blank line between sections kept",
      "\n\n## Archived\n\n### 2026-03-01" in sb.text(sb.a), sb.text(sb.a)[-700:])
sb.close()

# 2. A whole thread in one call. The fenced lines that look like headers stay
#    inside their entry.
sb = Sandbox()
r = sb.run(sb.a, "archive", CHANNEL, "THIRD subject", "SECOND subject", "Resolved: thread closed.")
check("thread: exits 0", r.returncode == 0, r.stderr[-300:])
active, archived, _ = sections(sb.text(sb.a))
check("thread: both gone from Active", "THIRD" not in active and "SECOND" not in active)
check("thread: the untouched entry stays", "FIRST subject" in active)
check("thread: both carry the outcome", archived.count("Resolved: thread closed.") == 2)
check("thread: file order kept, newest first",
      archived.index("THIRD subject") < archived.index("SECOND subject") < archived.index("OLD subject"))
check("thread: fenced look-alike headers moved with their entry",
      "## not a section\n### 2026-01-01 not an entry\n```\n\nSecond body, after the fence.\n\nResolved: thread closed."
      in archived, archived[:600])
check("thread: nothing duplicated", sb.text(sb.a).count("Second body, after the fence.") == 1)
sb.close()

# 3. Refusals change nothing and say why.
sb = Sandbox()
before = sb.text(sb.a)
head_before = sb.git(sb.a, "rev-parse", "HEAD").stdout

r = sb.run(sb.a, "archive", CHANNEL, "subject", "Resolved: x.")
check("ambiguous: exit 64", r.returncode == 64, f"rc={r.returncode}")
check("ambiguous: lists the candidates",
      all(s in r.stderr for s in ("FIRST subject", "SECOND subject", "THIRD subject")), r.stderr)

r = sb.run(sb.a, "archive", CHANNEL, "NO SUCH ENTRY", "Resolved: x.")
check("no match: exit 64", r.returncode == 64, f"rc={r.returncode}")
check("no match: names the match and lists Active", "NO SUCH ENTRY" in r.stderr and "FIRST subject" in r.stderr, r.stderr)

r = sb.run(sb.a, "archive", CHANNEL, "OLD subject", "Resolved: x.")
check("archived-only match: exit 64", r.returncode == 64, f"rc={r.returncode}")

r = sb.run(sb.a, "archive", CHANNEL, "not an entry", "Resolved: x.")
check("fenced look-alike is not an entry: exit 64", r.returncode == 64, f"rc={r.returncode}")

r = sb.run(sb.a, "archive", CHANNEL, "FIRST subject", "2026-03-01 peer", "Resolved: x.")
check("two matches, one entry: exit 64", r.returncode == 64, f"rc={r.returncode}")

r = sb.run(sb.a, "archive", CHANNEL, "FIRST subject", "NO SUCH ENTRY", "Resolved: x.")
check("one good, one bad: exit 64, nothing moved", r.returncode == 64, f"rc={r.returncode}")

r = sb.run(sb.a, "archive", CHANNEL, "FIRST subject")
check("no outcome: exit 64", r.returncode == 64, f"rc={r.returncode}")

r = sb.run(sb.a, "archive", CHANNEL, "FIRST subject", "")
check("empty outcome: exit 64", r.returncode == 64, f"rc={r.returncode}")

r = sb.run(sb.a, "archive", CHANNEL, "FIRST subject", "Resolved: one\n### 2026-09-09 forged headline")
check("multi-line outcome: exit 64", r.returncode == 64, f"rc={r.returncode}")

r = sb.run(sb.a, "archive", CHANNEL, "FIRST subject", "### 2026-09-09 forged headline")
check("outcome starting with #: exit 64", r.returncode == 64, f"rc={r.returncode}")

r = sb.run(sb.a, "archive", CHANNEL, "FIRST subject", "```")
check("outcome that is a code fence: exit 64", r.returncode == 64, f"rc={r.returncode}")

r = sb.run(sb.a, "archive", CHANNEL, "", "Resolved: x.")
check("empty match: exit 64", r.returncode == 64, f"rc={r.returncode}")

r = sb.run(sb.a, "archive", "missing.md", "FIRST subject", "Resolved: x.")
check("unknown file: exit 64", r.returncode == 64, f"rc={r.returncode}")

check("refusals: file unchanged", sb.text(sb.a) == before)
check("refusals: no commit made", sb.git(sb.a, "rev-parse", "HEAD").stdout == head_before)
check("refusals: lock released", not (sb.a / ".handoff.lock.d").exists())
sb.close()

# 4. A file with no `## Archived` header gets one.
no_archived = BASELINE.split("\n## Archived\n")[0]
sb = Sandbox(baseline=no_archived)
r = sb.run(sb.a, "archive", CHANNEL, "FIRST subject", "Won't fix: dropped.")
check("no Archived header: exits 0", r.returncode == 0, r.stderr[-300:])
text = sb.text(sb.a)
check("no Archived header: one is added after Active",
      text.count("\n## Archived\n") == 1
      and text.index("\n## Active\n") < text.index("\n## Archived\n"))
tail = text.split("\n## Archived\n", 1)[1]
check("no Archived header: entry and outcome under it",
      "FIRST subject" in tail and tail.rstrip().endswith("Won't fix: dropped."), tail)
check("no Archived header: entry left Active",
      "FIRST subject" not in text.split("\n## Archived\n", 1)[0])
sb.close()

# 5. The entry was posted from the other clone and is not local yet: archive
#    pulls before it looks.
sb = Sandbox()
r = sb.run(sb.b, "append", CHANNEL, "### 2026-03-04 peer → fixture: FOURTH subject\n\nFourth body.")
check("pull first: the other side's append lands", r.returncode == 0, r.stderr[-300:])
r = sb.run(sb.a, "archive", CHANNEL, "FOURTH subject", "Resolved: seen.")
check("pull first: exits 0", r.returncode == 0, r.stderr[-300:])
active, archived, _ = sections(sb.text(sb.a))
check("pull first: archived the entry it had to fetch",
      "FOURTH subject" not in active and "Fourth body.\n\nResolved: seen." in archived)
sb.close()

# 6. Remote unreachable: exit 4, and the archive is kept as a local commit.
sb = Sandbox()
shutil.rmtree(sb.remote)
r = sb.run(sb.a, "archive", CHANNEL, "FIRST subject", "Resolved: offline close.")
check("offline: exit 4", r.returncode == 4, f"rc={r.returncode} {r.stderr[-200:]}")
r2 = sb.run(sb.a, "archive", CHANNEL, "NO SUCH ENTRY", "Resolved: x.")
check("offline, no match: says the pull failed", r2.returncode == 64 and "pull before archiving failed" in r2.stderr, r2.stderr)
check("offline: says the change is kept", "kept" in r.stderr, r.stderr)
check("offline: archive is in the file", "Resolved: offline close." in sb.text(sb.a))
check("offline: and committed",
      sb.git(sb.a, "status", "--porcelain").stdout.strip() == ""
      and "archive" in sb.git(sb.a, "log", "-1", "--format=%s").stdout)
sb.close()

# 7. Unsafe repository states: refuse, change nothing, never make a commit that
#    a later abort would drop.
sb = Sandbox()
(sb.a / ".git" / "rebase-merge").mkdir()
before = sb.text(sb.a)
r = sb.run(sb.a, "archive", CHANNEL, "FIRST subject", "Resolved: x.")
check("rebase in progress: exit 3", r.returncode == 3, f"rc={r.returncode} {r.stderr[-200:]}")
check("rebase in progress: file unchanged", sb.text(sb.a) == before)
check("rebase in progress: left for the human, not aborted", (sb.a / ".git" / "rebase-merge").is_dir())
sb.close()

sb = Sandbox()
(sb.a / CHANNEL).write_text(sb.text(sb.a).replace(
    "First body.", "<<<<<<< HEAD\nFirst body.\n=======\nOther body.\n>>>>>>> theirs"))
sb.git(sb.a, "commit", "-q", "-am", "markers committed by mistake")
before = sb.text(sb.a)
r = sb.run(sb.a, "archive", CHANNEL, "FIRST subject", "Resolved: x.")
check("conflict markers: exit 3", r.returncode == 3, f"rc={r.returncode} {r.stderr[-200:]}")
check("conflict markers: file unchanged", sb.text(sb.a) == before)
sb.close()

# Conflict markers quoted inside a code fence are body text, not a conflict.
sb = Sandbox(baseline=BASELINE.replace(
    "Third body.", "Third body.\n\n```\n<<<<<<< HEAD\nquoted\n>>>>>>> theirs\n```"))
r = sb.run(sb.a, "archive", CHANNEL, "THIRD subject", "Resolved: quoted markers are fine.")
check("fenced conflict markers: archived", r.returncode == 0, f"rc={r.returncode} {r.stderr[-200:]}")
sb.close()

# The pull itself conflicts: both clones changed the same line. The rebase is
# aborted, nothing is archived, and the local commit survives.
sb = Sandbox()
for clone, word in ((sb.b, "theirs"), (sb.a, "ours")):
    (clone / CHANNEL).write_text(sb.text(clone).replace("First body.", f"First body, {word}."))
    sb.git(clone, "commit", "-q", "-am", f"edit {word}")
sb.git(sb.b, "push", "-q", "origin", "HEAD:main")
head_before = sb.git(sb.a, "rev-parse", "HEAD").stdout
r = sb.run(sb.a, "archive", CHANNEL, "FIRST subject", "Resolved: x.")
check("pull conflict: exit 3", r.returncode == 3, f"rc={r.returncode} {r.stderr[-200:]}")
check("pull conflict: rebase aborted, local commit kept",
      not (sb.a / ".git" / "rebase-merge").exists()
      and sb.git(sb.a, "rev-parse", "HEAD").stdout == head_before)
check("pull conflict: nothing archived, no markers",
      "Resolved: x." not in sb.text(sb.a) and "<<<<<<<" not in sb.text(sb.a))
sb.close()

# A code fence that is never closed hides every header after it.
sb = Sandbox(baseline=BASELINE.replace("Third body.", "Third body.\n\n```\nnever closed"))
before = sb.text(sb.a)
r = sb.run(sb.a, "archive", CHANNEL, "THIRD subject", "Resolved: x.")
check("unclosed fence: refused", r.returncode == 1 and "fence" in r.stderr, f"rc={r.returncode} {r.stderr[-200:]}")
check("unclosed fence: file unchanged, no second Archived header", sb.text(sb.a) == before)
sb.close()

# `sync` never commits a temp file left by a killed run.
sb = Sandbox()
(sb.a / f"{CHANNEL}.handoff.tmp.4242").write_text("half-written\n")
(sb.a / "note.md").write_text("a real pending change\n")
r = sb.run(sb.a, "sync")
check("sync: exits 0", r.returncode == 0, r.stderr[-300:])
tracked = sb.git(sb.a, "ls-files").stdout
check("sync: commits the real change, not the temp file",
      "note.md" in tracked and "handoff.tmp" not in tracked, tracked)
sb.close()

# 8. Usage text names the verb.
sb = Sandbox()
r = sb.run(sb.a, "bogus")
check("usage: mentions archive", r.returncode == 64 and "archive" in r.stderr, r.stderr)
sb.close()

print()
if failures:
    print(f"{len(failures)} FAILED: {failures}")
    sys.exit(1)
print("All handoff archive tests passed.")
