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
