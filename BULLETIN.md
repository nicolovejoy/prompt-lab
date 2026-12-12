# Cross-project bulletin

Maintained in `prompt-lab`. Cross-project conventions, recommended setups, and
tactical guidance you (or Claude) should keep in mind when working on any of
your projects. Read on-demand with `/bulletin`; a one-line digest surfaces in
`/readup` at session start.

Entries are ordered by date, newest first. When advice changes, edit the
entry — history lives in git. When advice no longer applies, delete the entry.

---

## 2026-12-11 — Smoke an unmerged branch as a signed-in user by serving it on the prod origin

Scope: any repo whose app signs in per origin (Firebase Auth, OAuth cookies, a passkey) and keeps a signed-in browser profile for smokes

**The profile is signed in on the prod origin only, so a branch that needs real user
data could only be smoked after merge. Serve the local build on the prod origin
instead.** Found in musicforge (2026-12-04), in one Playwright script attached to the
profile over CDP:

1. Open prod, unregister the service worker and delete its caches. Otherwise it
   serves the old bundle and bypasses routing.
2. `context.route('https://prod-origin/**')`, and fulfil each request from the local
   dev server: `route.fetch({ url: 'http://localhost:PORT' + path })`, then
   `route.fulfill({ response })`. Requests to other hosts (APIs, auth, storage) pass
   through untouched.
3. Drive the app as usual. Sign-in state, IndexedDB and third-party tokens are
   prod's; the code is the branch's.

What it cost four failed runs to learn:

- Turn the dev server's live reload off (Vite: `server.hmr: false`, in a temp config
  outside the repo that merges the real one, on its own port). With it on, the page
  reloads forever.
- Routes die when the script disconnects, so the smoke is one script, not a series
  of attach-and-run snippets. Open a fresh page and close it at the end.
- Wait on the true end state, not on text that is also there at the start. A wait
  for "saved." matched "0 of 3 saved." and the page closed mid-write.
- Styling did not load this way in musicforge (cause not found). It proves function,
  not layout.
- It writes to the real account behind the profile. Use a test account and say what
  was left on it.
- Send output to a file and give the script its own watchdog timeout. A hung run
  piped through `tail` shows nothing until it ends.

## 2026-12-01 — The last check before merge runs CI's exact command

Scope: every repo with CI

**A check that runs a faster stand-in for CI can report green on a broken branch.**
Two ways it happened:

- **A narrower command.** In ibuild4you (2026-08-22), three implementers, three task
  reviews and the controller all reported "type-check clean" on a Next.js branch that
  did not build. `tsc --noEmit` checks Next's generated route types under `.next/types`,
  and a fresh worktree has no `.next`, so it checked nothing. Only the final review ran
  `npm run build`. In a Next.js worktree, run the build before claiming type-clean.
  More generally, per-task reviews verify their own scope, so something must own the
  whole-branch run of the command CI runs, never a subset.
- **A pipe.** `npm test | tail` reports `tail`'s exit code, not the test runner's: a
  Playwright run with 14 failures showed exit 0 (byside, 2026-08-14). The same goes for
  `| head` and `| grep`. Redirect to a file and check the status:
  `npm test > run.log 2>&1; echo "EXIT=$?"`.

## 2026-12-01 — A background mirror needs a reconciler

Scope: any repo that copies writes into a second store

**A fire-and-forget copy with a swallowed error is not eventually consistent; it is
lossy.** In ibuild4you (2026-08-22), membership writes were mirrored into Garm with a
2s timeout and a catch that logged one warning. That was harmless while the app's own
store was in charge. When sign-in started reading Garm and failing closed, every
missed copy became a lockout: a real member could not sign in for three days while
the app looked correct everywhere Nico could see.

- Pair the mirror with a periodic job that recomputes from the source and fixes the
  differences, as `check_public_allowlist.py` does for prompt-lab's public tables.
- Making a dependency fail closed makes its uptime critical. Add it to the app's
  health check in the same change.
- An auth guard written `if (secret && header !== secret)` turns itself off when the
  secret is unset. Fail closed when the config is missing.

## 2026-12-01 — Point Nico at a small folder by printing its path

Scope: every repo

**When a task's output is a few files in one folder (screenshots, drafts, exports),
print the folder's full absolute path on its own line.** Nico's terminal makes the
path clickable and it opens in Finder, so he sees every file at once. His words,
2026-12-01: "I like when you give me the directory name, i can click on it and it
opens finder. convenient."

- Only for a folder with a handful of files. In a big folder he has to hunt, so name
  the specific files instead.
- Write the whole path from `/`, never `~` or a path relative to the repo, so the
  click resolves.
- One file to read or edit is still a `code <path>` command.

## 2026-11-20 — A new op:// reference comes with its `op item create` command

Scope: every repo with a `.env.tpl`

**When an agent adds an `op://` reference to a `.env.tpl`, the same message hands
Nico the `op item create` command that makes that exact item.** Never "create it in
the 1Password app". Nico's instruction, 2026-11-06, from elusion: the by-hand route
cost three failed `op inject` runs over two days. The item was first missing, then
created in `dev-secrets` while the reference named `Private`. One command pins the
vault, title and field, so the reference and the item cannot drift apart.

- The command creates the secret field with the literal placeholder
  `replace-this-value`. Nico then pastes the real value into that field in 1Password.
  The real value never goes on a command line: `op` itself warns that arguments are
  logged in shell history and visible to other processes.
- Give the command and the reference together, so they can be compared at a glance:

  ```
  op item create --category "API Credential" --vault dev-secrets --title elusion-openai 'credential=replace-this-value'
  ```

  `OPENAI_API_KEY=op://dev-secrets/elusion-openai/credential`
- Vault is `dev-secrets`, and the title is project-prefixed (2026-07-28 entry). Check
  the title is free with `op item list --vault dev-secrets`. Never fetch a value into
  a session.
- A secret the project mints for itself (session secret, service key) is still
  generated by 1Password with `--generate-password` (2026-07-28 entry). It needs no
  placeholder and no paste.
- An unreplaced placeholder fails late, not at `op inject`: the reference resolves,
  and the app then sends `replace-this-value` as its key. If a provider answers 401
  right after a new item, look there first.

What to do in your repo: nothing now. Apply it the next time a `.env.tpl` gains a
line.

---

## 2026-11-10 — WebKit test runs record no frames on a Mac

Scope: every repo with a Playwright WebKit project (today: anomatom, musicforge)

**A WebKit run that records trace screenshots or video while the display is asleep
can end the login session.** macOS WindowServer keeps every captured window buffer
until a display wakes, and at 65,536 it aborts. That happened on the laptop on
2026-11-09 at 15:55. It is a macOS bug (Apple FB25101947); Playwright closed
https://github.com/microsoft/playwright/issues/43066 with no fix on its side.

- Measured here: with the display off, three WebKit runs with trace on added 6,200
  buffers in four minutes. With the display on, the same runs added none. The
  buffers were released the moment the display woke.
- In any config with a WebKit project, set `screenshots: false` on the trace for
  local runs, for example `trace: { mode: 'retain-on-failure', screenshots: false }`,
  and leave video off. CI on Linux may keep them. The trace keeps DOM snapshots,
  network and console; it loses only the filmstrip.
- With that set, `--trace on` on the command line stays safe (tested on 1.64.1:
  0 frames recorded, against 110 without it).
- Plain `page.screenshot` is fine. Edge, Chromium and Firefox are unaffected.
- Do not wrap runs in `caffeinate -d`. It cannot wake a display that is already
  asleep, it does nothing with the lid shut, and around a command it ignores `-t`,
  so a hung runner keeps the display on with no limit.
- To check a machine: `ioclasscount IOSurface` reads 400 to 900 when healthy.

What to do in your repo: if a Playwright config has a WebKit project, make the
change above. Then re-sync the shared block, which now carries this rule. Review
the `git diff`, then commit.

```
~/.claude/bin/sync-shared-md.sh --apply ./CLAUDE.md
```

---

## 2026-11-04 — Never ask Nico to recall a past moment

Scope: every repo, every agent

**No "think of the last time X happened" or "walk me through the last time…"
questions**, nor anything else he can only answer by remembering an event. Nico's
instruction, 2026-11-03. It overrides the brainstorming skill's suggested question
style. Look the history up yourself (`~/.claude/prompt-history.db`, git, logs, the
data), then propose something concrete for him to react to, or ask directly what
he wants.

What to do in your repo: re-sync the shared block, which now carries this rule.
Review the `git diff`, then commit.

```
~/.claude/bin/sync-shared-md.sh --apply ./CLAUDE.md
```

---

## 2026-10-29 — Screenshots and private output live outside the repo

Scope: every repo

**Nothing private goes inside a checkout, even gitignored.** On 2026-10-29 a
`vercel --prod` from prompt-lab's repo root, instead of `web/`, deployed the whole
folder. For seven minutes https://prompt-labs.org served gitignored reports, job logs
and real-data screenshots. Gitignore keeps files out of git, not out of a deploy.

Already done for you:
- **The Playwright MCP now saves to `~/.claude/state/playwright-mcp/`**
  (`--output-dir`, global config). Restart a session to pick it up.
- **Your `.playwright-mcp/` folder was moved** to
  `~/.claude/state/playwright-mcp/old/<repo>/`, scratch files included. Nothing was
  deleted. If you kept a working file there, fetch it from that folder.

What to do in your repo:
- **A script that writes screenshots of real data** (signed-in prod or preview pages)
  writes outside the checkout, e.g. `~/.claude/state/<repo>/`. Screenshots of
  synthetic fixtures may stay in the repo. ibuild4you's `scripts/e2e-*` and
  `scripts/lib/preview-login.mjs` write to `.playwright-mcp/`; that is the case to fix.
- **Deploy only from the directory Vercel expects.** If a wrong-directory deploy
  would upload the checkout, guard it the way prompt-lab did: a `.vercelignore` that
  uploads nothing but a `vercel.json` whose build exits 1 with the right command.

---

## 2026-10-29 — Before handing Nico a smoke, try running it yourself

Scope: any web app, when a smoke needs a second signed-in account, a rare failure, or iPad/iPhone Safari

**Most smokes that look like they need Nico don't.** On 2026-10-28 musicforge's agent
smoked three merged PRs on prod with no help, including a two-account sync flow.
Before writing smoke steps for Nico, check whether one of these runs it:

- **A second signed-in account.** Keep account B in its own Edge profile
  (`--user-data-dir`), signed in once by hand and launched with
  `--remote-debugging-port`. A short node script attaches with
  `chromium.connectOverCDP`, runs one snippet, prints the result and leaves the browser
  open. With the Playwright MCP holding account A, that is two independent signed-in
  browsers. Copy `musicforge/tools/smoke/`. That profile window is headed and takes
  focus (2026-10-28 entry). Whether it stays signed in under `--headless=new` is
  unchecked; try that first.
- **A failure that happens rarely.** Force it rather than wait for it. A Playwright
  route that calls `route.fetch()` and never fulfills lets the real backend act while
  the page never hears back. That reproduced a one-off prod hang on demand.
- **iPad or iPhone Safari.** Xcode's iOS Simulator plus macOS's built-in `safaridriver`:
  `safaridriver -p 4444`, then a WebDriver session with `platformName: iOS`,
  `safari:useSimulator: true` and `safari:deviceUDID`. It is real WebKit and works by
  screenshot (`xcrun simctl io … screenshot`). Every session starts signed out, so it
  needs an email/password test account: an ordinary user, never an admin (see
  2026-10-08), with its password passed through `op run`. It is a Safari tab, not the
  installed home-screen app.
- **After any deploy,** update the service worker and reload every test browser before
  reading anything, or it keeps the old bundle.

Still Nico's: finger taps on a real device, the installed home-screen app, and OAuth
sign-in in a fresh browser.

---

## 2026-10-28 — Playwright runs headless; commit the CLAUDE.md re-sync

Scope: every repo

**A headed browser takes focus on Nico's Mac**, so Playwright runs headless. The
shared-conventions block gained a "Browser testing runs headless" rule, and it was
re-synced into every CLAUDE.md. `git diff CLAUDE.md` shows only that block: commit it.

- The audit found no test config forcing headed mode. The windows came from the global
  Playwright MCP server, now `--headless`.
- For a visual check, take a screenshot or a trace and open it with
  `npx playwright show-trace <trace.zip>`. Headed, `--debug`, `--ui` and `PWDEBUG`
  only when Nico asks in that session.
- The fleet sync now manages CLAUDE.md only. A leftover `AGENTS.md` stops being
  refreshed; delete it (see the 2026-10-16 entry).

---

## 2026-10-16 — Codex is retired; delete AGENTS.md and commit the CLAUDE.md re-sync

Scope: every repo

**Claude Code is the only agent now.** Nico stopped using Codex on 2026-10-15 and
prompt-lab stripped it from the tooling (PR #89). Three things follow in each repo:

- **Delete `AGENTS.md`.** Its only reader was Codex. `git rm AGENTS.md` and commit. The
  shared block in `CLAUDE.md` is still the one place conventions live.
- **Commit the uncommitted `CLAUDE.md` change** you will find: the shared-conventions
  block was re-synced fleet-wide to drop the two Codex rules (`codex/` branch prefix,
  command-form rule). `git diff CLAUDE.md` shows only that block.
- **A `codex/*` branch on origin is work to triage, not a live agent.** Every local-only
  branch from the retired `~/src/<repo>-codex` clones was pushed unchanged. Merge,
  cherry-pick or delete each; nobody is working on them.

`$source-command-*`, `~/.codex`, `~/.agents` and the `*-codex` clones are gone or going.
Treat any remaining Codex instruction in a repo's docs as history.

---

## 2026-10-15 — Test browsers run in Edge; Chrome is Nico's

Scope: every repo that runs Playwright (tests, phone/layout checks, the Playwright MCP server)

**Launch Edge, never Chrome or bundled Chromium, for anything automated.** Several
Chrome-looking windows at once made it impossible to tell a test run from Nico's own
browser. Edge is installed once per machine (`brew install --cask microsoft-edge`)
and Playwright drives it through the `msedge` channel, so a test window is visibly
not Chrome.

- `playwright.config`: on each Chromium project, `use: { channel: 'msedge' }`, or
  set `channel: 'msedge'` in `launch()` for a hand-rolled runner.
- The global Playwright MCP server passes `--headless --browser msedge`, pinned to
  `@playwright/mcp@0.0.83` (2026-10-28); nothing to do per repo.
- WebKit and Firefox projects are unaffected; they were never the confusion.

**The one exception is the claude-in-chrome extension**, which drives the real
signed-in Chrome on purpose (see the 2026-10-08 entry below). Edge is for
throwaway browsers; Chrome is for Nico's sessions.

Each repo's agent flips its own config. prompt-lab did its phone check and the MCP
server on 2026-10-15.

## 2026-10-08 — Prod smoke tests: drive the real signed-in Chrome, ask once per session

Scope: any web app with sign-in, when a Claude Code session needs to confirm a change is live in prod

**The session runs the prod smokes itself** through the claude-in-chrome extension,
which drives Nico's real Chrome with his real signed-in session, instead of handing
him steps to click through. Assert against the DOM with `javascript_tool` (heading
text, hrefs, `title` attributes, empty-state copy), take one screenshot where layout
order matters, and report each smoke as pass or fail with that evidence. First used
in musicforge on 2026-09-17: five dashboard smokes cleared in a few minutes.

**Ask once per session, before the first use:** which account that Chrome is signed
into, and whether it is OK to drive it. After a yes, the rest of that session's
smokes run without asking again. A step that needs a second device, or that other
people can see (starting a live session, posting, sending), still goes to Nico or
gets its own confirmation.

**Why not the alternatives:**
- Playwright opens a fresh, signed-out browser, and Google/Apple sign-in can't
  realistically be automated. A separate Edge profile signed in once by hand gets
  around that for a second account (2026-10-29 entry).
- A prod "test admin" account is a standing reader over real users' data. It needs
  allowlist, rules and deploy changes, and the session can't read its password anyway.
- A fake admin is fine for an emulator-backed e2e test with seeded data. That covers
  regressions, not "is it live in prod".

When a step does go to Nico, the self-contained smoke-test rule in the shared
conventions block still applies.

## 2026-09-20 — Two Home Assistant panels that read stale, not wrong

Scope: home-assistant, and anything that authenticates against it

**Restart HA before believing its Network-adapter panel.** HA builds the adapter
list at startup, so after a network change the panel reports the old state. It is
stale, not wrong — restarting is the read, not a fix.

**A UI list is evidence about the UI, not about every credential in the system.**
HA's token card listing a single token proved nothing about what else could
authenticate. The only test that answers the question is whether the consumer
actually authenticates.

## 2026-09-20 — On a phone, prefer a real route over a modal

Scope: any web UI with a mobile view

Any overlay positions against the *layout* viewport, not the visual one, so a
`position: fixed` sheet slides off-screen as soon as the user pinch-zooms. There is
no CSS fix worth the effort — give the content a real route instead of a modal.


## 2026-08-17 — Worktrees: one per mutating agent, not one per feature

Scope: all projects, any time two or more agents write files in the same repo concurrently

Git operations are tree-global — `stash`, `checkout`, `reset`, and `clean` don't
know which agent authored which hunk. On 2026-08-13 in person-tracking, one
subagent ran `git stash` to A/B-compare a fix against HEAD and wiped a second
subagent's uncommitted work tree-wide. Recovered with `git stash pop`, but only
because the second agent noticed its files had reverted and said so.

**Give each file-mutating agent its own `git worktree`** whenever it might run
concurrently with another mutating agent — not per feature, per agent. Two
mechanisms already do this:

- The Agent tool's `isolation: "worktree"` option, for subagent dispatch.
- The `superpowers:using-git-worktrees` skill, for a solo session starting
  feature work that needs isolation.

Read-only agents (audits, scouts, `Explore`) are safe to share a tree — this
only applies to agents that write. If agents must share a tree anyway, tell
each explicitly not to run `stash`/`reset`/`checkout`, and check `git status`
after each returns.

---

## 2026-08-06 — Xcode: two red suites that aren't real failures

Scope: every Xcode project — raconte, MusicForge, anything using XcodeGen

Both of these present as a **failing test suite with no failing test**, which is
the worst possible disguise: the natural response is to go debug code that was
never broken. Each cost about an hour in raconte on 2026-08-05.

**1. A generated `.xcodeproj` goes stale on every checkout, not just on
`project.yml` edits.** Where the project file is gitignored and produced by
`xcodegen generate`, switching to a branch that lacks a file the current project
references fails as a bare `** TEST FAILED **` naming no test. The real error is
buried far above:

```
error: Build input files cannot be found: '…/FrameClockSink.swift'
```

It cost a whole 15-run flake experiment that reported 15/15 "failures" — every
one a stale project, measuring nothing. **Run `xcodegen generate` after every
branch switch**, and treat a failure naming no test as a build error until you've
grepped for `error:` in the log.

**2. Never pipe `xcodebuild` through `head` (or any early-closing pipe).** The
closed pipe kills xcodebuild mid-run and leaves its simulator runner wedged,
which corrupts the simulator's accessibility service. The damage then lands on
*unrelated* UI tests, as timeouts rather than assertion failures:

```
Failed to get list of active applications: Timed out while fetching attributes
'XC_kAXXCAttributeFocusedApplications'
```

**The tell is timing, not the message**: an untouched test that normally takes
41 s took 441 s in the poisoned run. If a UI suite fails and the durations look
absurd, suspect the simulator, not the diff. Recover with `xcrun simctl shutdown
all` then `erase`. Same applies after any interrupted UI run — shut the
simulators down before re-running, and let a boot finish before launching tests
(an immediate re-run after `shutdown all` fails with "Timed out trying to boot
simulator after waiting 60.00s").

Use `> file.log 2>&1` and grep the file. Never `| head`.

---

## 2026-08-02 — Dates: UTC at rest, Pacific on display

Scope: every project that stores a timestamp or draws a date axis

**Timestamps are stored in UTC. A calendar day shown to a human is
`America/Los_Angeles`.** Those are different layers and the bug is always
conflating them.

How it surfaced: the Prompt Lab dashboard drew an `Aug 3` bar at 5:30pm on
Aug 2. Not a label bug — three different clocks disagreed and nothing in the
codebase declared which one owned a value:

- the raw tables were UTC (SQLite `datetime('now')` is UTC, which is easy to
  forget), so 13 prompts typed on Aug 2 afternoon were genuinely stamped Aug 3;
- the summary writers used naive `datetime.now()` — mini-local Pacific;
- every frontend axis was built with `new Date(…).toISOString().slice(0,10)`,
  which is **UTC**.

The rules that fall out:

- **Store UTC. Never store local time.** It reads fine and cannot be migrated
  across a DST boundary without loss — there is no offset that is correct for
  a whole table.
- **`toISOString().slice(0, 10)` is not a local date.** This is the single
  most common instance: it looks like "today" and is UTC, so every chart axis,
  zero-filled date range and "is this fresh" check rolls over at 5pm Pacific in
  summer. Use `Intl.DateTimeFormat('en-CA', { timeZone: 'America/Los_Angeles' })`
  — `en-CA` yields `YYYY-MM-DD`, so it drops into the same string comparisons.
- **A bare `date(col)` in SQL over UTC-stamped rows buckets in UTC.** Pass the
  zone explicitly at the grouping site.
- **Say which clock owns a value**, in a comment or a name, wherever a date
  crosses a layer boundary. Every instance of this bug was invisible because
  both sides looked like a plain `YYYY-MM-DD` string.

Cron schedules are a related trap: Vercel crons are UTC-only, so `0 15 * * *`
is 8am Pacific in summer and **7am in winter**. If a job's hour matters, say so
where it's declared.

---

## 2026-07-28 — Secrets: .env.tpl of op:// references, piped straight to the platform

Scope: all projects with deployed secrets

The pattern that worked cleanly for rock-art-fab's Fly app — make it the
default everywhere:

- **Every credential lives in 1Password `dev-secrets`, one item per credential,
  project-prefixed titles** (`rockart-google-oauth`, `rockart-resend`,
  `rockart-session-secret`). Per-project API keys (one Resend key per project),
  never shared across apps. Create items via `op item create` one-liners Claude
  drafts and Nico runs — that pins the exact title/field path to reference.
- **Self-minted secrets (service keys, session secrets) are GENERATED by
  1Password, not by hand** (added 2026-08-02): Claude hands one command, the
  value never exists in chat or clipboard —
  `op item create --category password --vault dev-secrets --title <project>-<purpose> --generate-password='letters,digits,32'`
  then pipe it to the platform:
  `op read "op://dev-secrets/<title>/password" | vercel env add NAME production --sensitive --force -y`
  — the flags are mandatory: newer CLIs ask `? Store as sensitive?` BEFORE the
  value prompt and it silently eats the piped line (cost a failed write
  2026-08-02). Stdin is the value; the trailing newline is the submit — bare
  pipe, never `tr -d '\n'`. Verify with `vercel env ls` — a good write reads
  seconds old. Never the generate-then-save-then-paste flow.
- **The repo commits only `.env.tpl`**: `KEY=op://dev-secrets/<item>/<field>`
  lines (unquoted), plus non-secret config baked in as plain values.
  `.gitignore` gets `.env`, `.env.local`, `.env.*.local`.
- **Loading is one pipe, no plaintext on disk or in scrollback** (Nico runs it;
  the block-secrets hook rightly stops Claude):
  - Fly: `op inject -i .env.tpl | fly secrets import --app <app> --stage`
  - Local dev: `op inject -i .env.tpl -o .env.local`
  - Vercel projects keep using Vercel env vars as before.
- Rotation = update the 1Password item, rerun the same pipe. The `.env.tpl` in
  git is the always-current inventory of what the app needs.

## 2026-07-19 — Spell out every ask fresh (no "commands above")

Scope: all projects

Whenever Claude asks Nico to do something manually — click session, command
sequence, open a file, test steps — that message must carry the COMPLETE
instructions: full paths, every command, every step, restated even if they
appeared earlier. Never reference "the command above" / "as before": the
scrollback fills with superseded copies and finding the current one is a
headache. Repetition beats scrolling. (Generalizes the existing smoke-test
rule to all asks; also in `~/.claude/CLAUDE.md`.)

## 2026-07-19 — Opening files: bare path on its own line, not an `open` command

Scope: all projects

iTerm lets Nico right-click a file path to open it — no copy-paste needed. So
when Claude wants him to open a file (image, PDF, report, anything non-command):

- Write a short label line ("Open this file:"), then the bare absolute path
  **alone on its own line**. Multiple files = one path per line.
- Do NOT wrap file-opening in an `open …` fenced command block — that forces a
  copy-paste for something one right-click does.
- The 📋 COPY-THE-BELOW fenced-block convention still applies to actual shell
  commands; this replaces it only for opening files.

## 2026-07-08 — Measurement minimalism (analytics/telemetry policy)

Scope: all projects

**Add a metric only when you have a question it answers, at the coarsest
granularity that answers it** — never because collection is easy. Full
rationale: `prompt-lab/docs/measurement-policy.md`. The short version:

- The beacon stays anonymous by construction (no cookies, no stable IDs,
  daily-rotating visitor hash). Anything that can follow a person across days
  crosses the GDPR/ePrivacy consent line and buys a banner + compliance story
  on every site at once. Don't.
- Several sites have single-digit users Nico knows by name (by-side.net ≈ one
  attorney under an NDA) — fine-grained "anonymous" analytics deanonymize at
  that N. Session paths / time-on-page there = surveilling a specific person.
- Rich signal belongs on authenticated server-side surfaces with a specific
  purpose (ibuild4you `api_usage` is the model), not in client-side tracking.
- New beacon events: one named event at a time, each with an issue stating the
  question it answers (e.g. `login`, prompt-lab#10).

## 2026-07-05 — Playwright browser hygiene (stray "Chrome for Testing" instances)

Scope: all projects

Playwright browsers were accumulating as orphans on Nico's machines (issue
prompt-lab#8, diagnosed in a musicforge session). Two rules for Claude:

- **Call `browser_close` when you're done** with `mcp__playwright__*` work.
  Each session that touches those tools gets its own browser; leaving it open
  is the main source of strays.
- **Don't SIGKILL `playwright test`** (double Ctrl+C, hard kills). Let runs
  exit or time out gracefully — killed runners orphan their headless browsers.

Safety net: `reap-playwright.sh` (synced via prompt-lab's install.sh) runs as
an async global SessionStart hook and kills any `ms-playwright` process whose
parent is launchd (PPID 1) — i.e. genuine orphans only. Do NOT "clean up" with
a bare `pkill -f ms-playwright`: that kills live sessions' browsers too.

## 2026-06-24 — Intentions fully removed (prompt-lab)

Scope: prompt-lab (informational for all)

"Intentions" (the synthesized per-project goal list) are **gone**, not just
frozen. Deprecated 2026-06-23 (generation off), then removed entirely on
2026-06-24 after the rows were purged — the data was noise (one project hit
180 "active") and nothing rendered it after the dashboard redesign.

Removed: the `intentions` table (dropped local; Turso copy pending a manual
`turso db shell promptlab "DROP TABLE IF EXISTS intentions;"`), all store
methods, `web/api/intentions.py`, the `synthesizer.py --intentions` flag +
`synthesize_intentions()`, the sync, the `/roadmap` + `gc-read.sh` intentions
subcommands, and the mobile PWA's IntentionsTab.

This is a rip-out, not reversible. If goal-tracking ever returns, build it
fresh — the old completion/abandon logic never fired.

## 2026-06-06 — Cloud (remote) agent sessions

Scope: all projects

Claude Code on the web runs in an ephemeral container, not your laptop/mini.
Consequences:

- **Branch namespace.** Cloud agents work on `cloud/<feature>` branches off
  `main` and open a PR. Local sessions must NOT commit to a `cloud/*` branch
  while its agent is active — that's how histories diverge and pushes collide.
  `/readup`'s `git fetch` + `git status -sb` surfaces any divergence at the
  next local session start.
- **No local telemetry.** Cloud sessions have no `~/.claude/prompt-history.db`,
  no installed slash commands, no venv, no Turso creds. So `/readup` and
  `/handoff` don't run there, and cloud work is currently INVISIBLE to
  prompt-lab's dashboard. Known gap — accepted for now; revisit if cloud
  usage grows enough to matter.
- **Handoff recipe.** To dispatch work: push the plan + any done tasks to a
  `cloud/<feature>` branch, then tell the cloud agent to execute it
  autonomously, commit per task, and open a PR when lint+test+build are green.
  Visual smoke stays with you on the Vercel preview.

---

## 2026-05-13 — Browser automation scope (Playwright MCP)

Scope: all projects

Playwright MCP is installed at user scope. Use it for ad-hoc UI verification
— not as a substitute for the test suite.

Permissions by target:
- **localhost** (any port): full access. Navigate, click, type, fill forms,
  screenshot, read DOM.
- **Vercel preview URLs** (`*.vercel.app` and branch deploys): full access.
  Treat them as ephemeral.
- **Production** (the canonical custom domain for the project): READ-ONLY by
  default. Navigate and screenshot are fine. Do NOT click, type, submit forms,
  or otherwise mutate state without explicit per-action approval from Nico.
  When in doubt about whether a URL is production, ask before clicking.

Reproducing a bug on production? Capture via screenshot + DOM read, then
reproduce on localhost or a preview deploy.

---

## 2026-05-13 — Per-project Anthropic workspaces

Scope: all projects that use the Anthropic SDK

Each project should have its own Anthropic workspace + API key, not a shared
key. Reasons: independent cost visibility, independent revocation, and blast
radius containment if a key leaks (see notemaxxing 2026-04 incident, ~$54).

All five active projects (notemaxxing, prntd, musicforge, prompt-lab,
ibuild4you) are on their own workspaces as of 2026-05-17. When wiring a new
project: keep the key in 1Password, load via `.env.tpl` pattern, never
commit. See `prompt-lab/claude_api.py` for the env-loading convention and
`prompt-lab/docs/cost-tracking.md` for how the workspace ID flows into the
Admin API cost pipeline.
