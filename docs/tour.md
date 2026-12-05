# A tour for a new reader

For an experienced programmer who is new to Claude Code and wants to see what a
year of daily use looks like. Read in this order. Each stop names the files and
what to take from them.

This repository is one person's setup. Copy ideas, not the installation; the
[README](../README.md#running-it-yourself) says why a fresh clone does not run.

## 1. The instruction file

Read [`CLAUDE.md`](../CLAUDE.md). Claude Code loads it at the start of every
session in this repository, so it is the agent's standing brief.

What to notice:

- It records what the code cannot say: invariants, traps that cost time, and
  decisions that are closed.
- It stays under a size limit. Detail moves to `docs/` and the file keeps a
  pointer. `/workflow-maintenance` does the trimming.
- Each rule is one or two lines. Its reason and date are one pointer away, so
  a later reader can tell whether it still applies.

Start your own with ten lines. Add a rule when something goes wrong twice.

## 2. Session start and end

Read [`workflow/commands/readup.md`](../workflow/commands/readup.md) and
[`workflow/commands/handoff.md`](../workflow/commands/handoff.md).

An agent starts each session with no memory of the last one. `/readup` gives it
the state of the project. `/handoff` writes down what the next session needs. A
slash command is a markdown file of instructions in `~/.claude/commands/`; a
first version of each can be twenty lines.

## 3. Hooks

Read [`workflow/hooks/`](../workflow/hooks/). A hook is a shell script that
Claude Code runs on an event, configured in `~/.claude/settings.json`.

- `session-start.sh` adds context before the first prompt.
- `log-prompt.sh` records every prompt.
- `block-secrets.sh` stops a command before it runs. Its test file,
  `test-block-secrets.sh`, and the notes in [current work](current-work.md)
  show what a command hook can and cannot enforce.

Use a hook for anything that must happen every time. An instruction in
`CLAUDE.md` is a request; a hook is enforced.

## 4. Review before a pull request

Read [`.claude/agents/reviewer.md`](../.claude/agents/reviewer.md) and
"Landing a change" in `CLAUDE.md`.

The agent that wrote a change reviews it poorly. A second agent with no history
of the work reads only the diff and the rules. Two rounds at most.

## 5. Writing down failures

Read "The failure shape this repo keeps hitting" in `CLAUDE.md`, then the
[full account](failure-shape.md), [invariants](invariants.md),
[traps](traps.md) and [settled decisions](settled.md).

Eight incidents had one cause: a job kept running after its output stopped. The
section names the pattern and the rules that came from it. This is ordinary
engineering practice, written so that an agent applies it without being told
again.

## 6. Several repositories

Read [the handoff channel](handoff-repo-plan.md),
[`BULLETIN.md`](../BULLETIN.md) and
[`workflow/claude-md-shared.md`](../workflow/claude-md-shared.md).

This matters only once agents work in more than one repository. Notes between
repositories go through a shared log, and common conventions are copied into
each `CLAUDE.md` from one source.

## 7. The data system

Read [data and access](data-and-access.md) if the dashboard interests you. It
covers what is stored where, what is synced, and who can read it.

## Also

[14 things learned](vibe-coding-lessons.md) is a short field guide written for
another newcomer. It is the fastest read here.
