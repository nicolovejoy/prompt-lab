# Opt-out from the shared-conventions sync: plan

Written 2026-12-12. Built 2026-12-14 (steps 1 to 4); steps 5 to 7 are owed
until `./workflow/install.sh` has run. Asked for by ear-worm on 2026-12-04: its
co-builder gets rules from the shared block that conflict with his own.

Three things the build added to the design below:

- `SHARED_OPTOUT=/path` overrides the list, as `CLAUDE_MD_SHARED` does the
  block. The tests use it so no result depends on the installed list.
- `unknown` carries its reason in brackets, and the fleet prints that line
  for each member in place of a bare `unknown`.
- `scripts/test_sync_shared_md.py` now runs in CI. It did not before.
- The name is taken from where the write would land: the target's own
  symbolic links are followed and its directory is resolved with `pwd -P`.
  Review found that a symlink to a Fossil checkout otherwise got past the
  list under its alias name.

Known and left: with git failing for a reason other than "not a repository",
the resolver falls back to the directory name, so a target in a subdirectory
of an opted-out repository is not matched. The fleet and `/readup` only pass
root-level files, so they cannot reach it.

## What was true before the build

- `sync-shared-md.sh --check` on ear-worm's `CLAUDE.md` prints `missing`, so
  every `/readup` there offers the apply command.
- `sync-shared-fleet.sh --apply` refreshes a `missing` file, so a fleet apply
  would add the block to ear-worm.
- ear-worm has no `CLAUDE.local.md`. It is a Fossil checkout.

## Decided

- An opted-out repository that already holds a block is left alone. `--check`
  still prints `opted-out` and says a block is present. Nothing removes it.
  (Nico, 2026-12-12.)

## Decided: where the record lives

(Nico, 2026-12-12.) `workflow/shared-optout.txt` in this repo, one project name per
line, `#` comments allowed, installed by copy to `~/.claude/shared-optout.txt`.

Reasons:

- The list is fleet policy, and the block's source and the fleet script are
  both here. One place to read what the sync does and to whom.
- A machine-local file that nothing versions is lost with the machine. The
  next fleet apply then adds the block, and nothing says a record went
  missing. That is this repo's failure shape.
- Publishing the list discloses nothing new. `docs/current-work.md`, already
  public, names ear-worm and the request.
- The private handoff clone would keep it versioned and private, but it makes
  two scripts that run at every session start depend on a notes repository.

The cost: a second repository that opts out is named in a public file. If that
ever matters, move the list to the handoff clone then.

## Design

**Matching.** The project name comes from `_gc_project.sh`, run in the
target file's directory. It is the one resolver and already handles Fossil.
A target under `.claude/` resolves from the directory above it.

**A list that cannot be read is not an empty list.** The file ships with the
repo, comment-only when nobody has opted out. The script reads the installed
copy and falls back to the copy next to it, as it does for the canonical
block. If neither exists, or the resolver is missing or returns nothing:

- `--check` prints `unknown: could not read the opt-out list` and exits 3.
- `--apply` refuses and writes nothing.

**`sync-shared-md.sh`.**

- `--check` on an opted-out target prints `opted-out: <target>` and exits 0.
  With a block present it adds `(block present, left alone)`.
- `--apply` on an opted-out target prints a refusal to stderr and exits 7.
  It writes nothing, and never creates the file.
- The opt-out test runs before the `absent` test, so an opted-out repository
  with no `CLAUDE.md` reads `opted-out`, not `absent`.

**`sync-shared-fleet.sh`.** `opted-out` joins the known states. It is never
applied and is not a problem. Exit 7 from the helper is never reached,
because the fleet applies only `behind` and `missing`.

**`/readup`.** `conv()` in `readup-checks.sh` already passes the state
through. `workflow/commands/readup.md` gains `opted-out` in the silent list.

**Nico's own sessions in ear-worm.** An untracked `CLAUDE.local.md` there
holding `@~/.claude/claude-md-shared.md`. The import works only in the Claude
Code harness, which is the only place his sessions run. That file is
ear-worm's to add: send it as a handoff note, do not write it from here.

## Steps

1. Tests first, in `scripts/test_sync_shared_md.py` and
   `scripts/test_sync_shared_fleet.py`: opted-out check (with and without a
   block, with no file), refused apply leaves the file byte-identical, missing
   list refuses, fleet reports and skips, Fossil member opted out.
2. `workflow/shared-optout.txt` with `ear-worm`, and its `install_file` line
   in `workflow/install.sh`.
3. `sync-shared-md.sh`, then `sync-shared-fleet.sh`.
4. `workflow/commands/readup.md` and `scripts/test_readup_md_structure.py`
   if it pins the state list.
5. Reviewer, PR, merge. Then Nico runs `./workflow/install.sh`: the fix is
   not live until the copies under `~/.claude/` are replaced.
6. Check: `~/.claude/bin/sync-shared-fleet.sh --check` shows ear-worm as
   `opted-out`, and `/readup` in ear-worm says nothing about conventions.
7. Handoff note to ear-worm: the opt-out is live, and the `CLAUDE.local.md`
   to add.

## Not in scope

- Removing a block from a repository that opts out later.
- Opting out of part of the block.
