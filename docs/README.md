# Documentation

New readers start with [the tour](tour.md). Agents read `CLAUDE.md` for core
rules and follow the pointers below instead of loading every plan.

## Start here

| Need | Read |
| --- | --- |
| What this is and what is in it | [README](../README.md) |
| A reading order for someone new to Claude Code | [Tour](tour.md) |
| Lessons from building with an agent | [14 things learned](vibe-coding-lessons.md) |

## Current

| Need | Read |
| --- | --- |
| Open work and deferred decisions | [Current work](current-work.md) |
| Storage, privacy, authentication | [Data and access](data-and-access.md) |
| The recurring failure and the rules from it | [Failure shape](failure-shape.md) |
| What must never be broken, with reasons | [Invariants](invariants.md) |
| Running and writing tests | [Testing](testing.md) |
| Before touching launchd, sync legs, health targets, Vercel env or public drafts | [Traps](traps.md) |
| Before proposing to change a settled decision | [Settled decisions](settled.md) |
| Costs and measurement | [Cost tracking](cost-tracking.md), [measurement policy](measurement-policy.md) |
| Health checks and machines | [Health convention](health-convention.md), [Pi inventory](pi-inventory.md) |
| Installing or changing the page-view beacon | [Beacon interface](beacon.md) |
| Why each shared convention exists | [Shared conventions detail](shared-conventions-detail.md) |
| Letting a repository opt out of the shared block (list: `workflow/shared-optout.txt`) | [Opt-out plan](shared-conventions-optout-plan.md) |
| Notes between repositories | [Handoff channel](handoff-repo-plan.md) |
| Routine versus historical scripts | [Script inventory](../scripts/README.md) |
| Publishing to the public endpoint | [Public drafts](../drafts/README.md) |
| Access control through Garm (built, not rolled out) | [Garm integration](garm-consumer-plan.md) |

## Design records

Each of these describes what was proposed at the time. An unchecked box in one
is not a task.

| Subject | Read |
| --- | --- |
| Nightly jobs as one ordered run | [Nightly pipeline](nightly-pipeline-plan.md) |
| Project renames without rewriting rows | [Alias layer](alias-layer-plan.md) |
| Google sign-in | [OAuth plan](phase2-oauth-plan.md) |
| Dashboard layout | [Dashboard redesign](dashboard-redesign-plan.md) |
| Smaller commands and this index | [Workflow cleanup](workflow-cleanup-plan.md) |
| Access needs across repositories | [Garm needs assessment](garm-needs-assessment.md) |
| Why Codex was removed | [Codex removal record](remove-codex-plan.md) |
| Why an earlier decision was made | [History](history.md) |
| Older plans and retired source | [Archived plans](archive/README.md), [archived source](../archive/README.md) |

Keep current status in the owning document above. When a plan is finished, mark
it historical and leave a redirect if it moves. Keep public drafts and the
record of decisions.
