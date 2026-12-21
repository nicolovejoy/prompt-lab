# Settled decisions

Decisions not worth re-litigating, with the reasoning. `CLAUDE.md` lists each in
one line; read the full entry here before proposing to change one. Do not re-open
any of them without new evidence or Nico's instruction.
Moved out of `CLAUDE.md` 2026-12-03 to cut what every session loads.

- **UptimeRobot is the sensor AND the pager; prompt-lab samples nothing and pages for
  nothing.** 5-min polling, free tier, 3-month retention — a watcher on our own
  Vercel+Turso+Resend stack would die with the watched. No Pi, no launchd sampler.
- **The health email's grading lag is deliberate — don't "simplify" it.** Escalation
  is one day late for a single dead night (the newest remote row is still age 1 the
  next morning); two dead nights escalate on time via the 2→1 age rule. And a bad
  night stays red up to 7 days with no acknowledgement path, because re-running the
  date adds a row and never clears one. Loud-for-a-week was the point.
- **OAuth is hand-rolled in Python, zero new deps** — a confidential client doing its own
  code exchange, so the `id_token` arrives over TLS and needs no JWT verification. Spec:
  `docs/phase2-oauth-plan.md`. `verify_token` requires `role` and `email`
  **keys** (key-presence, not truthiness) — that subtlety is load-bearing.
- **No display names in the sign-ins panel** — a name would cost the log's anonymity. When a
  second reader joins (#43), use a stable opaque per-user id (HMAC of email under a salt).
- **First-party beacon over Vercel Analytics** — drains are Pro-only, Hobby has no read API.
  Hosting-neutral, writes cloud-direct.
- **The public tier's curation is the consumer's job** — the `selected-projects` MDX manifest
  is the source of truth; `docs/public-allowlist.txt` mirrors it and gates *writes*.
- **The public-draft division of labour:** the machine refuses anything regex-able (paths,
  emails, tokens, DB hosts, unedited quotes, prose <15 words or ≥75% similar). The human owns
  named people/orgs, identifiability-by-description, unreleased plans, sensitive detail.
- **`private` on `project_metadata` is cosmetic only** — a hide-toggle gating no API.
  `public_counts` is the real gate.
- **The nightly jobs run on the LAPTOP and nowhere else, and there is exactly one sender**
  (2026-08-20) — two loaded readers means two emails a night. The mini runs nothing.
- **DB ownership is federated — Option B, 2026-08-10.** Raw prompts stay machine-local; each
  machine pushes processed rows to Turso, the merge point. `daily_summaries` clobber is solved
  by the per-machine parts table across MACHINES; `weekly_rollups` still isn't, deferred until
  it bites. For two agents on one machine, the new handoff source uses whole-day context
  and revision-checked saves (2026-09-14). The paired live check passed. Routine
  handoff now saves session summaries; explicit full handoff and nightly daily
  synthesis use revision-checked whole-day saves. See the validation doc for gates.
- **Prompt ratings are abandoned (2026-08-14)** — columns exist, 0 rows ever rated, no code
  ever wrote them. They stay (harmless); don't revive without a new idea.
- **Ask is mothballed, not deleted** — `web/api/ask.py` and the modal are reachable from
  `#/about`, and deleting it would not drop `ANTHROPIC_API_KEY` (the health email's joke uses it; the Todos by-type classifier that also did was removed 2026-09-28).
- **Any future account split must *move* `~/.claude/prompt-history.db`, never copy it** — a
  second copy of every raw prompt is a privacy regression.
- **The recountly.org UptimeRobot monitor stays until raconte posts teardown notice** in the
  handoff channel — the site still answers 307; do not delete it as cruft.
- **Machine-voice convention:** AI-authored text renders italic + muted with `↳ from claude`.
- **Resend stays on Pro — 2026-09-07, consolidation CANCELLED.** The free plan rested on a
  wrong count (**11 domains, not ~37**) and `musicforge.org` was never on Resend. Return-path
  `send.` subdomains consume no slot; `span.`/`mail.` subdomains are separate entries.
  `musicforge.org`'s SPF must be **extended** (`include:icloud.com`), never replaced.
- **Garm is active again; the January 2027 sunset is cancelled — 2026-10-29 (#94 closed).**
  The cancel trigger was met: real per-app admins (Nico's brother on tideline, Eric on
  musicforge). Garm becomes the one record of who administers which app; apps read it
  and never copy it (ibuild4you
  `docs/superpowers/specs/2026-10-29-loop-apps-and-garm-admins-design.md`). prompt-lab
  carries the plan to garm and the app repos. Its own dashboard stays `GARM_GATING` off.
- **Codex is retired — 2026-10-16.** Nico stopped using it; stage 1 of
  `docs/remove-codex-plan.md` removed the Codex command renderer, host-identity
  branches, AGENTS.md machinery and `cx`/`duet` launchers. History rows keep their
  `codex:` owners and the `*-codex` project aliases stay so old sessions still read.
  Don't re-add a second agent path without a new decision.
- **`block-secrets.sh` does not parse quotes, on purpose (2026-11-21).** A quoted commit message, note or PR body that mentions a reader command, an `op` command or a secret file is blocked; pass it by heredoc or from a file. A quote-aware version was built and dropped (PR #122's first three commits): two review rounds each found ways past its parser, and on 6,000 real commands it cleared no more false blocks than the simple version. A second attempt cut quoted text out with `sed` before expanding wildcards; review showed mis-paired quote marks hid unquoted words. What shipped expands every word, as before, and drops only a bare `.*` split out of a quoted search pattern. A small scanner (`mark_quoted_stars`) decides that. The quoted string must hold no reader verb, must be more than `.*` alone and must not start with a colon (a git pathspec). The exception is off for a command that names a second shell (`sh`, `ssh`, `eval` and the rest of `RUNNER`) and for anything unusual (a `#`, a backslash, a backtick, `$(` inside double quotes). What it gives up against the old hook: a quoted `.*` that something outside that list expands later from a string that names no reader, such as `python3 -c "glob.glob('.*')"`.
- **`block-secrets.sh`: what it still lets through is accepted (2026-12-03).** Two holes were closed that day. A heredoc fed to a shell (`bash <<EOF`, `cat <<EOF | sh`, `ssh host <<EOF`, `xargs`) is now checked like the rest of the command, and one fed to an interpreter or a database shell (`python3 - <<EOF`, `node`, `psql`) is checked for an env file named as written, the secrets directories, and `op read`, `op item get` and `--reveal`. The rest of the line after `<<TAG` is kept. The reader list gained `diff`, `dd` (with `if=`), `tac`, `nl` and `paste`, and a copier (`cp`, `mv`, `install`, `ln`, `rsync`, `scp`) in a command that names a secret file and `/dev/stdout`, `/dev/stderr`, `/dev/tty` or `/dev/fd/N` is blocked. `jq` was left off the list: a filter such as `.env` reads as a file name. Cost, measured on 28,531 past commands: 66 more blocked (139 before), every one a file-edit script that names an env file in its text. Run such an edit from a script file, or use the Edit tool. These stay open, on purpose:
  - A script written to a file and then run. No command hook can see it, which is why interpreter heredocs get the light check only: wildcards in them are not expanded (`glob.glob(".e*")` passes), and key, pem and credentials names do not count there.
  - A secret file reached through a variable (`F=.env; cat "$F"`).
  - A recursive read that names no file: `grep -rn KEY .`, and its twin with a catch-all pattern, `find . -name "*" -exec cat {} +`.
  - A reader the list cannot see: `$(which cat) .env`, `{cat,.env}`, or one not on the list.
  - `strip_heredocs` takes a `<<` inside quotes for a heredoc. It tests only the line that opens the heredoc for a shell name, so a heredoc on a line that also runs `bash` or `docker` is read as shell, and one piped to a shell from a later line (`{ cat <<EOF` ... `} | bash`, or `python3` with the `<<EOF` on a continuation line) is not checked.
  - In an interpreter heredoc, `op inject` without `-o`, `op run` with a child that prints the environment, and `op item create --format`.
