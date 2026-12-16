"""
scripts/test_sync_shared_md.py — the shared-conventions sync script must
work identically against a CLAUDE.md-named and an AGENTS.md-named target,
using the same canonical source and content hash for both.

Standalone runner (no pytest in this repo).
"""
import subprocess
import tempfile
import os
import re
import shutil
import sys

REPO_DIR = subprocess.run(
    ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True
).stdout.strip()
SCRIPT = os.path.join(REPO_DIR, "workflow", "bin", "sync-shared-md.sh")

failures = []


def check(name, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {name}" + (f" — {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(name)


with tempfile.TemporaryDirectory() as tmp:
    canonical = os.path.join(tmp, "shared-source.md")
    with open(canonical, "w") as f:
        f.write("# Shared conventions\n\n- Rule one\n- Rule two\n")

    # An opt-out list naming nobody, so the result never depends on the list
    # installed on the machine running the tests.
    nobody = os.path.join(tmp, "nobody-opted-out.txt")
    with open(nobody, "w") as f:
        f.write("# nobody\n")
    env = {**os.environ, "CLAUDE_MD_SHARED": canonical, "SHARED_OPTOUT": nobody}

    def run(mode, target):
        return subprocess.run(
            [SCRIPT, mode, target], env=env, capture_output=True, text=True
        )

    for target_name in ("CLAUDE.md", "AGENTS.md"):
        target = os.path.join(tmp, target_name)
        bespoke = f"# {target_name} project instructions\n\nKeep this content.\n"
        with open(target, "w") as f:
            f.write(bespoke)

        apply_result = run("--apply", target)
        check(f"--apply adds a block to {target_name}", os.path.exists(target))
        check(f"--apply on {target_name} exits 0", apply_result.returncode == 0)

        check_result = run("--check", target)
        check(
            f"--check reports in sync for {target_name}",
            check_result.returncode == 0 and "in sync" in check_result.stdout,
            check_result.stdout,
        )

        with open(target) as f:
            content = f.read()
        check(f"{target_name} contains canonical body", "Rule one" in content and "Rule two" in content)
        check(f"{target_name} preserves content outside the block", content.startswith(bespoke))

        # Editing the body without changing the recorded marker is local damage,
        # not ordinary fleet lag. Check must expose it and apply must not erase it.
        tampered = content.replace("- Rule one", "- Locally changed rule", 1)
        with open(target, "w") as f:
            f.write(tampered)
        tampered_result = run("--check", target)
        check(
            f"--check reports tampered body for {target_name}",
            tampered_result.returncode == 1 and "tampered" in tampered_result.stdout,
            tampered_result.stdout,
        )
        refused_result = run("--apply", target)
        with open(target) as f:
            after_refusal = f.read()
        check(
            f"--apply refuses tampered {target_name}",
            refused_result.returncode == 6 and after_refusal == tampered,
            refused_result.stderr,
        )
        with open(target, "w") as f:
            f.write(content)

    # Both targets must carry the SAME hash — same canonical source, same stamp.
    with open(os.path.join(tmp, "CLAUDE.md")) as f:
        claude_content = f.read()
    with open(os.path.join(tmp, "AGENTS.md")) as f:
        agents_content = f.read()
    claude_hash = re.search(r"v=([a-f0-9]+)", claude_content)
    agents_hash = re.search(r"v=([a-f0-9]+)", agents_content)
    check(
        "CLAUDE.md and AGENTS.md carry the same content hash",
        claude_hash and agents_hash and claude_hash.group(1) == agents_hash.group(1),
    )

    # A canonical change leaves the old block internally valid: it is behind,
    # not tampered. Explicit apply updates it and preserves bespoke text.
    with open(canonical, "a") as f:
        f.write("- Rule three\n")
    for target_name in ("CLAUDE.md", "AGENTS.md"):
        target = os.path.join(tmp, target_name)
        behind_result = run("--check", target)
        check(
            f"--check reports clean behind state for {target_name}",
            behind_result.returncode == 1 and "behind" in behind_result.stdout,
            behind_result.stdout,
        )
        refresh_result = run("--apply", target)
        refreshed_result = run("--check", target)
        with open(target) as f:
            refreshed = f.read()
        check(f"--apply refreshes behind {target_name}", refresh_result.returncode == 0)
        check(f"refreshed {target_name} returns to in sync", refreshed_result.returncode == 0)
        check(f"refresh preserves bespoke {target_name} content", "Keep this content." in refreshed)

    missing_target = os.path.join(tmp, "MISSING.md")
    with open(missing_target, "w") as f:
        f.write("# Existing file without a shared block\n")
    missing_result = run("--check", missing_target)
    check("--check reports missing block", missing_result.returncode == 1 and
          "missing" in missing_result.stdout)
    check("--apply adds a missing block", run("--apply", missing_target).returncode == 0)

    absent_target = os.path.join(tmp, "ABSENT.md")
    absent_result = run("--check", absent_target)
    check("--check distinguishes an absent file", absent_result.returncode == 2 and
          "absent" in absent_result.stdout)

    malformed_target = os.path.join(tmp, "MALFORMED.md")
    with open(malformed_target, "w") as f:
        f.write("""<!-- SHARED-CONVENTIONS:BEGIN v=000000000000 -->
bad
<!-- SHARED-CONVENTIONS:BEGIN v=000000000000 -->
<!-- SHARED-CONVENTIONS:END -->
""")
    malformed_before = open(malformed_target).read()
    malformed_result = run("--check", malformed_target)
    malformed_apply = run("--apply", malformed_target)
    check("duplicate markers are tampered", malformed_result.returncode == 1 and
          "tampered" in malformed_result.stdout)
    check("--apply refuses malformed markers", malformed_apply.returncode == 6 and
          open(malformed_target).read() == malformed_before)

# --- opt-out -----------------------------------------------------------------
# A repository named in the opt-out list is reported as opted-out and never
# written to. A list that cannot be read is "could not check", never "nobody".
with tempfile.TemporaryDirectory() as tmp:
    tmp = os.path.realpath(tmp)
    canonical = os.path.join(tmp, "shared-source.md")
    with open(canonical, "w") as f:
        f.write("# Shared conventions\n\n- Rule one\n")
    optout = os.path.join(tmp, "shared-optout.txt")
    with open(optout, "w") as f:
        f.write("# Repositories that do not take the shared block.\n"
                "\n"
                "quiet-repo   # asked 2026-12-04\n"
                "  quiet-fossil\n"
                "# loud-repo\n")
    nobody = os.path.join(tmp, "nobody.txt")
    with open(nobody, "w") as f:
        f.write("")
    env = {**os.environ, "CLAUDE_MD_SHARED": canonical, "SHARED_OPTOUT": optout}
    seed_env = {**env, "SHARED_OPTOUT": nobody}

    def run(mode, target, env=env, cwd=None, script=SCRIPT):
        return subprocess.run([script, mode, target], env=env, cwd=cwd,
                              capture_output=True, text=True)

    def read(path):
        with open(path, "rb") as f:
            return f.read()

    def git_repo(name):
        path = os.path.join(tmp, name)
        os.mkdir(path)
        subprocess.run(["git", "init", "-q", path], check=True)
        return path

    def fossil_checkout(name):
        path = os.path.join(tmp, name)
        os.mkdir(path)
        with open(os.path.join(path, ".fslckout"), "w"):
            pass
        return path

    quiet = git_repo("quiet-repo")
    target = os.path.join(quiet, "CLAUDE.md")

    # No file at all: opted-out, not absent, and apply must not create one.
    r = run("--check", target)
    check("opted-out with no file reads opted-out, not absent",
          r.returncode == 0 and r.stdout.startswith("opted-out: ")
          and "block present" not in r.stdout, r.stdout + r.stderr)
    r = run("--apply", target)
    check("--apply on an opted-out repository exits 7 and creates no file",
          r.returncode == 7 and not os.path.exists(target) and "REFUSED" in r.stderr,
          r.stdout + r.stderr)

    # A file with no block.
    with open(target, "w") as f:
        f.write("# quiet-repo\n\nIts own rules.\n")
    before = read(target)
    r = run("--check", target)
    check("opted-out with a file and no block reads opted-out",
          r.returncode == 0 and r.stdout.startswith("opted-out: ")
          and "block present" not in r.stdout, r.stdout + r.stderr)
    r = run("--apply", target)
    check("--apply leaves an opted-out file byte-identical",
          r.returncode == 7 and read(target) == before, r.stdout + r.stderr)
    check("the refusal names the project", "quiet-repo" in r.stderr, r.stderr)

    # A file that already holds a block (it opted out later): left alone,
    # even when the block is behind.
    run("--apply", target, env=seed_env)
    with open(canonical, "a") as f:
        f.write("- Rule two\n")
    before = read(target)
    check("the seeded block is behind for a repository that has not opted out",
          "behind" in run("--check", target, env=seed_env).stdout)
    r = run("--check", target)
    check("opted-out with a block says the block is present and left alone",
          r.returncode == 0 and r.stdout.startswith("opted-out: ")
          and "(block present, left alone)" in r.stdout, r.stdout + r.stderr)
    r = run("--apply", target)
    check("--apply leaves an opted-out repository's old block byte-identical",
          r.returncode == 7 and read(target) == before, r.stdout + r.stderr)

    # .claude/CLAUDE.md belongs to the repository above it.
    os.mkdir(os.path.join(quiet, ".claude"))
    nested = os.path.join(quiet, ".claude", "CLAUDE.md")
    r = run("--check", nested)
    check("a target under .claude/ is opted out with its repository",
          r.returncode == 0 and r.stdout.startswith("opted-out: "), r.stdout + r.stderr)
    # With git failing for a reason other than "not a repository", the resolver
    # falls back to the directory name, which must not be ".claude".
    fake_bin = os.path.join(tmp, "fake-bin")
    os.mkdir(fake_bin)
    with open(os.path.join(fake_bin, "git"), "w") as f:
        f.write("#!/bin/sh\nexit 69\n")
    os.chmod(os.path.join(fake_bin, "git"), 0o755)
    broken_git = {**env, "PATH": fake_bin + os.pathsep + env["PATH"]}
    r = run("--check", nested, env=broken_git)
    check("a target under .claude/ is opted out even when git is failing",
          r.returncode == 0 and r.stdout.startswith("opted-out: "), r.stdout + r.stderr)

    # Fossil checkout, absolute and relative target.
    fossil = fossil_checkout("quiet-fossil")
    with open(os.path.join(fossil, "CLAUDE.md"), "w") as f:
        f.write("# quiet-fossil\n")
    before = read(os.path.join(fossil, "CLAUDE.md"))
    r = run("--check", os.path.join(fossil, "CLAUDE.md"))
    check("an opted-out Fossil checkout reads opted-out",
          r.returncode == 0 and r.stdout.startswith("opted-out: "), r.stdout + r.stderr)
    r = run("--check", "./CLAUDE.md", cwd=fossil)
    check("a relative target in an opted-out Fossil checkout reads opted-out",
          r.returncode == 0 and r.stdout.startswith("opted-out: "), r.stdout + r.stderr)
    r = run("--apply", "./CLAUDE.md", cwd=fossil)
    check("--apply with a relative target leaves the Fossil file byte-identical",
          r.returncode == 7 and read(os.path.join(fossil, "CLAUDE.md")) == before,
          r.stdout + r.stderr)

    # Names that are not on the list: a commented-out line and a prefix.
    for name in ("loud-repo", "quiet"):
        path = fossil_checkout(name)
        other = os.path.join(path, "CLAUDE.md")
        with open(other, "w") as f:
            f.write(f"# {name}\n")
        r = run("--check", other)
        check(f"{name} is not opted out",
              r.returncode == 1 and r.stdout.startswith("missing: "), r.stdout + r.stderr)
        check(f"--apply still writes to {name}",
              run("--apply", other).returncode == 0
              and run("--check", other).returncode == 0)

    # A list that cannot be read is not an empty list.
    gone = {**env, "SHARED_OPTOUT": os.path.join(tmp, "no-such-list.txt")}
    loud = os.path.join(tmp, "loud-repo", "CLAUDE.md")
    before = read(loud)
    r = run("--check", loud, env=gone)
    check("--check with no readable list prints unknown and exits 3",
          r.returncode == 3
          and r.stdout.startswith("unknown: could not read the opt-out list"),
          r.stdout + r.stderr)
    with open(canonical, "a") as f:
        f.write("- Rule three\n")
    r = run("--apply", loud, env=gone)
    check("--apply with no readable list refuses and writes nothing",
          r.returncode == 3 and read(loud) == before, r.stdout + r.stderr)
    fresh = os.path.join(tmp, "loud-repo", "NEW.md")
    r = run("--apply", fresh, env=gone)
    check("--apply with no readable list creates no file",
          r.returncode == 3 and not os.path.exists(fresh), r.stdout + r.stderr)
    r = run("--check", fresh, env=gone)
    check("--check with no readable list is unknown even for an absent file",
          r.returncode == 3 and r.stdout.startswith("unknown: "), r.stdout + r.stderr)

    # The resolver missing is the same: could not check.
    lonely_bin = os.path.join(tmp, "lonely", "bin")
    os.makedirs(lonely_bin)
    lonely = os.path.join(lonely_bin, "sync-shared-md.sh")
    shutil.copy(SCRIPT, lonely)
    r = run("--check", loud, script=lonely)
    check("--check without the project resolver prints unknown and exits 3",
          r.returncode == 3
          and r.stdout.startswith("unknown: could not read the opt-out list"),
          r.stdout + r.stderr)
    r = run("--apply", loud, script=lonely)
    check("--apply without the project resolver refuses and writes nothing",
          r.returncode == 3 and read(loud) == before, r.stdout + r.stderr)

    # Odd targets must not get past the list. The name comes from where the
    # write would really land, not from the path as typed.
    fossil_file = os.path.join(fossil, "CLAUDE.md")
    before = read(fossil_file)
    os.symlink(fossil, os.path.join(tmp, "ew"))
    via_dir = os.path.join(tmp, "ew", "CLAUDE.md")
    r = run("--check", via_dir)
    check("a symlinked directory into an opted-out checkout reads opted-out",
          r.returncode == 0 and r.stdout.startswith("opted-out: "), r.stdout + r.stderr)
    r = run("--apply", via_dir)
    check("--apply through a symlinked directory writes nothing",
          r.returncode == 7 and read(fossil_file) == before, r.stdout + r.stderr)

    other = fossil_checkout("other-repo")
    via_file = os.path.join(other, "CLAUDE.md")
    os.symlink(fossil_file, via_file)
    r = run("--check", via_file)
    check("a symlinked CLAUDE.md pointing into an opted-out checkout reads opted-out",
          r.returncode == 0 and r.stdout.startswith("opted-out: "), r.stdout + r.stderr)
    r = run("--apply", via_file)
    check("--apply through a symlinked CLAUDE.md writes nothing",
          r.returncode == 7 and read(fossil_file) == before, r.stdout + r.stderr)

    dangling = os.path.join(other, "NEW.md")
    os.symlink(os.path.join(fossil, "NEW.md"), dangling)
    r = run("--apply", dangling)
    check("--apply through a dangling symlink creates nothing in an opted-out checkout",
          r.returncode == 7 and not os.path.exists(os.path.join(fossil, "NEW.md")),
          r.stdout + r.stderr)

    deep = os.path.join(fossil, "not", "yet", "CLAUDE.md")
    r = run("--check", deep)
    check("a target in a directory that does not exist yet reads opted-out",
          r.returncode == 0 and r.stdout.startswith("opted-out: "), r.stdout + r.stderr)
    r = run("--apply", deep)
    check("--apply creates no directory in an opted-out checkout",
          r.returncode == 7 and not os.path.exists(os.path.join(fossil, "not")),
          r.stdout + r.stderr)
    r = run("--apply", "not/yet/CLAUDE.md", cwd=fossil)
    check("--apply with a relative path into a missing directory creates nothing",
          r.returncode == 7 and not os.path.exists(os.path.join(fossil, "not")),
          r.stdout + r.stderr)

    # A linked worktree of an opted-out git repository, under another name.
    subprocess.run(["git", "-C", quiet, "-c", "user.name=test", "-c",
                    "user.email=test@example.com", "-c", "commit.gpgsign=false",
                    "commit", "-q", "--allow-empty", "-m", "init"], check=True)
    worktree = os.path.join(tmp, "agent-1234")
    subprocess.run(["git", "-C", quiet, "worktree", "add", "-q", worktree],
                   check=True, capture_output=True)
    r = run("--check", os.path.join(worktree, "CLAUDE.md"))
    check("a linked worktree of an opted-out repository reads opted-out",
          r.returncode == 0 and r.stdout.startswith("opted-out: "), r.stdout + r.stderr)
    r = run("--apply", os.path.join(worktree, "NEW.md"))
    check("--apply writes nothing in a linked worktree of an opted-out repository",
          r.returncode == 7 and not os.path.exists(os.path.join(worktree, "NEW.md")),
          r.stdout + r.stderr)

    # A list saved with Windows line endings still matches.
    crlf = os.path.join(tmp, "crlf.txt")
    with open(crlf, "wb") as f:
        f.write(b"# list\r\nquiet-fossil\r\n")
    r = run("--check", fossil_file, env={**env, "SHARED_OPTOUT": crlf})
    check("a list with CRLF line endings still matches",
          r.returncode == 0 and r.stdout.startswith("opted-out: "), r.stdout + r.stderr)

    # No override and nothing installed: the list next to the script's
    # directory is read. An installed copy, when there is one, wins.
    inst = os.path.join(tmp, "inst")
    os.makedirs(os.path.join(inst, "bin"))
    for name in ("sync-shared-md.sh", "_gc_project.sh"):
        shutil.copy(os.path.join(os.path.dirname(SCRIPT), name), os.path.join(inst, "bin", name))
    shutil.copy(optout, os.path.join(inst, "shared-optout.txt"))
    inst_script = os.path.join(inst, "bin", "sync-shared-md.sh")
    empty_home = os.path.join(tmp, "empty-home")
    os.mkdir(empty_home)
    bare = {k: v for k, v in env.items() if k != "SHARED_OPTOUT"}
    bare["HOME"] = empty_home
    r = run("--check", fossil_file, env=bare, script=inst_script)
    check("with nothing installed, the list beside the script's directory is read",
          r.returncode == 0 and r.stdout.startswith("opted-out: "), r.stdout + r.stderr)
    os.mkdir(os.path.join(empty_home, ".claude"))
    shutil.copy(nobody, os.path.join(empty_home, ".claude", "shared-optout.txt"))
    r = run("--check", fossil_file, env=bare, script=inst_script)
    check("an installed list is read before the one beside the script",
          r.returncode == 1 and r.stdout.startswith("missing: "), r.stdout + r.stderr)

# The list this repo ships exists and holds one bare name per line. Which names
# it holds is policy, not something a test should pin.
shipped_list = os.path.join(REPO_DIR, "workflow", "shared-optout.txt")
check("the shipped opt-out list exists", os.path.isfile(shipped_list))
if os.path.isfile(shipped_list):
    with open(shipped_list) as f:
        names = [ln.split("#", 1)[0].strip() for ln in f]
    names = [n for n in names if n]
    check("every entry in the shipped list is one bare directory name",
          all(re.fullmatch(r"[A-Za-z0-9._-]+", n) for n in names), str(names))

print()
if failures:
    print(f"{len(failures)} FAILURE(S): {failures}")
    sys.exit(1)
print("All checks passed.")
